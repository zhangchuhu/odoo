"""Non-destructive Odoo -> COS replica. Run with the dedicated cos-venv."""
import argparse
import base64
import configparser
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import time
from collections import Counter
from contextlib import closing
from typing import NamedTuple

import psycopg2
import requests
from PIL import Image, ImageOps

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
BUCKET = "yingshi-odoo-1253172695"
REGION = "ap-guangzhou"
BASE = f"https://{BUCKET}.cos.{REGION}.myqcloud.com/"
TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
ENV = Path.home() / ".config/yingshi-odoo/cos.env"


class Row(NamedTuple):
    id: int
    company: int
    digest: str
    mime: str
    public: bool


def connect():
    conf = configparser.ConfigParser(interpolation=None)
    conf.read(ROOT / ".local/odoo.conf")
    c = conf["options"]
    if (c["db_host"], c["db_port"], c["db_name"]) != ("127.0.0.1", "5433", "mercado"):
        raise SystemExit("Unexpected Odoo target")
    db = psycopg2.connect(host=c["db_host"], port=c["db_port"], user=c["db_user"],
                          password=c["db_password"], dbname=c["db_name"], connect_timeout=5)
    db.autocommit = True
    return db


def client():
    from qcloud_cos import CosConfig, CosS3Client
    if ENV.stat().st_mode & 0o077 or ENV.stat().st_uid != os.getuid():
        raise SystemExit("Check cos.env ownership and chmod 600")
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read_string("[cos]\n" + ENV.read_text())
    c = cfg["cos"]
    if c.get("COS_BUCKET") != BUCKET or c.get("COS_REGION") != REGION:
        raise SystemExit("Unexpected COS target")
    if not c.get("COS_SECRET_ID") or not c.get("COS_SECRET_KEY"):
        raise SystemExit("Missing CAM credentials in cos.env")
    return CosS3Client(CosConfig(Region=REGION, SecretId=c["COS_SECRET_ID"],
        SecretKey=c["COS_SECRET_KEY"], Token=c.get("COS_SESSION_TOKEN") or None,
        Scheme="https", Timeout=25, AllowRedirects=False))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def original(cur, row):
    cur.execute("SELECT data FROM meli_optimization_artifact WHERE id=%s AND company_id=%s AND digest=%s",
                (row.id, row.company, row.digest))
    stored = cur.fetchone()[0]
    if stored is None:
        import primary
        return primary.media.read(cur, row.id, row.company, row.digest)
    raw = base64.b64decode(bytes(stored), validate=True)
    if not raw or digest(raw) != row.digest or len(raw) > 8388608:
        raise ValueError("Invalid original")
    return raw


def variants(raw, mime):
    with Image.open(io.BytesIO(raw)) as src:
        if Image.MIME.get(src.format) != mime or src.width * src.height > 50000000:
            raise ValueError("Invalid format or dimensions")
        image = ImageOps.exif_transpose(src)
        image.info.clear()
        for size in (800, 300):
            image.thumbnail((size, size), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            image.save(buf, format="WEBP", quality=84)
            yield str(size), buf.getvalue()


def keys(row):
    if not re.fullmatch("[0-9a-f]{64}", row.digest) or row.company != 1:
        raise ValueError("Unexpected object identity")
    prefix = f"production/companies/{row.company}/"
    suffix = f"{row.digest[:2]}/{row.digest}"
    if not row.public:
        return {"original": prefix + "private/" + suffix + "." + TYPES[row.mime]}
    return {"original": prefix + "originals/" + suffix + "." + TYPES[row.mime],
            "800": prefix + "previews/v1/800/" + suffix + ".webp",
            "300": prefix + "thumbnails/v1/300/" + suffix + ".webp"}


def anonymous(key, expected, public):
    with requests.get(BASE + key, timeout=20, allow_redirects=False, stream=True) as r:
        if not public:
            if r.status_code != 403:
                raise PermissionError("Private access check failed")
        elif r.status_code != 200 or digest(r.content) != expected:
            raise PermissionError("Public read check failed")


def ensure(cos, key, data, mime, public):
    from qcloud_cos import CosServiceError
    args = dict(Bucket=BUCKET, Key=key)
    try:
        cos.head_object(**args)
    except CosServiceError as exc:
        if exc.get_status_code() != 404:
            raise
        extra = {} if public else {"ACL": "private"}
        cos.put_object(**args, Body=data, ContentType=mime, EnableMD5=True,
                       CacheControl="public,max-age=86400" if public else "private,no-store",
                       **extra)
    result = cos.get_object(**args)
    body = result["Body"].get_raw_stream()
    try:
        remote = body.read(len(data) + 1)
    finally:
        body.close()
    if digest(remote) != digest(data):
        raise ValueError("Remote digest mismatch")
    if not public:
        anonymous(key, digest(data), False)
    return {"key": key, "sha256": digest(data), "size": len(data),
            "version": result.get("x-cos-version-id")}


def probe(cos, check_browser=True):
    buffer = io.BytesIO()
    Image.new("RGB", (12, 12), "#3873dd").save(buffer, format="WEBP")
    data = buffer.getvalue()
    for public in (False, True):
        key = f"staging/migration-test/{'public' if public else 'private'}-{digest(data)}.webp"
        ensure(cos, key, data, "image/webp", public)
        anonymous(key, digest(data), public)
    if check_browser:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=True)
            try:
                page = browser.new_page()
                page.set_content(f'<img src="{BASE + key}">', timeout=25000)
                if page.locator("img").evaluate("el => el.naturalWidth") != 12:
                    raise ValueError("Default domain inline image failed")
            finally:
                browser.close()
    print("COS public/private probes passed", flush=True)


def replicate(cur, cos, row, raw):
    paths = keys(row)
    files = {"original": raw}
    if row.public:
        files.update(variants(raw, row.mime))
    info = {name: ensure(cos, path, files[name], row.mime if name == "original" else "image/webp",
                         row.public) for name, path in paths.items()}
    cur.execute("""INSERT INTO mercado_cos_object
        (company_id,digest,public,bucket,object_key,size_bytes,variants)
        VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
        (row.company, row.digest, row.public, BUCKET, paths["original"], len(raw), json.dumps(info)))


def run(args):
    with closing(connect()) as db, db.cursor() as cur:
        cur.execute((HERE / "inventory.sql").read_text())
        rows = [Row(*x) for x in cur.fetchall()]
        print("inventory", len(rows), "unique", len({r.digest for r in rows}),
              "public", sum(r.public for r in rows), "private", sum(not r.public for r in rows), flush=True)
        if args.action == "inventory":
            return
        known, linked = set(), set()
        cos = None
        if args.action == "sync":
            cur.execute("SELECT pg_try_advisory_lock(hashtext('mercado.cos.sync'))")
            if not cur.fetchone()[0]:
                raise SystemExit("Sync already running")
            cos = client()
            cur.execute("SELECT to_regclass('mercado_cos_object')")
            if cur.fetchone()[0]:
                cur.execute("SELECT company_id,digest,public FROM mercado_cos_object WHERE bucket=%s", (BUCKET,))
                known.update(cur.fetchall())
                cur.execute("SELECT artifact_id,company_id,digest,public FROM mercado_cos_link")
                linked.update(cur.fetchall())
            rows = [r for r in rows if (r.id,r.company,r.digest,r.public) not in linked]
            if not rows:
                print("All linked")
                return
            probe(cos, not args.incremental)
            cur.execute((HERE / "schema.sql").read_text())
        stats = Counter()
        for row in rows[:args.limit]:
            identity = row.company, row.digest, row.public
            try:
                raw = original(cur, row)
                if identity not in known:
                    if cos:
                        replicate(cur, cos, row, raw)
                    else:
                        keys(row)
                        if row.public:
                            list(variants(raw, row.mime))
                    known.add(identity)
                    stats["objects"] += 1
                    stats["bytes"] += len(raw)
                if cos:
                    cur.execute("""INSERT INTO mercado_cos_link VALUES(%s,%s,%s,%s)
                        ON CONFLICT(artifact_id) DO UPDATE SET public=excluded.public
                        WHERE mercado_cos_link.digest=excluded.digest
                        AND mercado_cos_link.company_id=excluded.company_id""", (row.id,*identity))
                    if cur.rowcount != 1:
                        raise ValueError("Link mismatch")
                stats["records"] += 1
            except PermissionError:
                raise
            except Exception as exc:
                print("failed", row.id, type(exc).__name__, flush=True)
                stats["errors"] += 1
                if stats["errors"] >= 5:
                    break
            if stats["records"] % 100 == 0:
                print(dict(stats), flush=True)
        print(dict(stats), flush=True)
        if stats["errors"]:
            raise SystemExit(1)


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["inventory", "check", "probe", "sync"])
    parser.add_argument("--limit", type=int)
    parser.add_argument("--incremental", action="store_true")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("Positive limit required")
    if args.action == "probe":
        probe(client())
    else:
        run(args)

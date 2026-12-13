"""Durable, company-scoped staging. No cloud credentials in the Odoo process."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[5]
BASE = ROOT / '.local/image-storage'
BUCKET = 'yingshi-odoo-1253172695'
TYPES = ('image/jpeg', 'image/png', 'image/webp')
MAX = 8 * 1024 * 1024


def checked(raw, digest):
    if not raw or len(raw) > MAX or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError('Invalid image digest or size')
    return raw


def atomic(path, raw):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(f.name).unlink(missing_ok=True)


def cache(company, digest):
    if company != 1 or not re.fullmatch('[a-f0-9]{64}', digest):
        raise ValueError('Invalid image identity')
    return BASE / 'cache' / str(company) / digest


def linked(cur, aid, company, digest):
    cur.execute("""SELECT o.object_key FROM mercado_cos_link l
        JOIN mercado_cos_object o USING(company_id,digest,public)
        WHERE l.artifact_id=%s AND l.company_id=%s AND l.digest=%s AND o.bucket=%s""",
        (aid, company, digest, BUCKET))
    return cur.fetchone()


def stage(cur, aid, company, digest, raw):
    checked(raw, digest)
    cache(company, digest)
    token = os.urandom(16).hex()
    if shutil.disk_usage(BASE).free < 512 * 1024 ** 2 + len(raw):
        raise OSError('Low staging space')
    atomic(BASE / 'pending' / token, raw)
    cur.execute("""INSERT INTO mercado_cos_queue(artifact_id,token) VALUES (%s,%s)""", (aid, token))
    cur.execute("NOTIFY mercado_image_ready")


def read(cur, aid, company, digest, legacy=None):
    path = cache(company, digest)
    # Read the queue first. A reader can hold a snapshot older than the cloud upload.
    cur.execute("SELECT token FROM mercado_cos_queue WHERE artifact_id=%s", (aid,))
    pending = cur.fetchone()
    obj = linked(cur, aid, company, digest)
    if pending and re.fullmatch('[0-9a-f]{32}', pending[0]):
        try:
            return checked((BASE / 'pending' / pending[0]).read_bytes(), digest)
        except (OSError, ValueError):
            pass
    if obj or pending:
        try:
            raw = checked(path.read_bytes(), digest)
            path.touch()
            return raw
        except (OSError, ValueError):
            pass
    if obj:
        try:
            cmd = [str(ROOT / '.local/cos-venv/bin/python'),
                   str(ROOT / 'deploy/mercado/scripts/cos/fetch.py'), obj[0], digest]
            raw = checked(subprocess.check_output(cmd, timeout=35, stderr=subprocess.DEVNULL), digest)
            try:
                atomic(path, raw)
            except OSError:
                pass
            return raw
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    if legacy:
        return checked(legacy(), digest)
    raise OSError('No verified image available')

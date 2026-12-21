"""Daily local backup audit and manifest. Weekly read-only COS digest verification."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
import json
import logging
import os
import sys
import threading
import time

import primary
from primary import sync, fetch, media

local = threading.local()


def verify_once(item):
    digest, key, public = item
    try:
        if not hasattr(local, 'cos'):
            local.cos = sync.client()
        raw = fetch.fetch(local.cos, key, digest)
        if not public:
            sync.anonymous(key, digest, False)
        return raw
    except Exception as exc:
        if isinstance(exc, (ValueError, PermissionError)):
            raise
        local.__dict__.pop('cos', None)
        raise


def verify(item):
    for i in range(4):
        try:
            return verify_once(item)
        except Exception as exc:
            if i==3 or isinstance(exc, (PermissionError,ValueError)):
                print('verification error', item[0], type(exc).__name__, flush=True)
                return None
            time.sleep(2**i)



def audit(remote):
    os.umask(0o077)
    with closing(sync.connect()) as db, db.cursor() as cur:
        cur.execute("""SELECT a.id,a.company_id,a.digest,a.mime_type,l.public,o.object_key,o.variants
            FROM meli_optimization_artifact a LEFT JOIN mercado_cos_link l
            ON l.artifact_id=a.id AND a.digest=l.digest AND a.company_id=l.company_id
            LEFT JOIN mercado_cos_object o ON o.company_id=l.company_id AND o.digest=l.digest
            AND o.public=l.public AND o.bucket=%s WHERE a.company_id=1 AND a.mime_type LIKE 'image/%%'
            ORDER BY a.id""",(sync.BUCKET,))
        rows = cur.fetchall()
        cur.execute("SELECT count(*) FROM mercado_cos_queue WHERE attempts>0")
        retries = cur.fetchone()[0]
    unique = {(d,key,pub) for _,_,d,_,pub,key,_ in rows if key}
    missing = sum(not r[5] for r in rows)
    failed = 0
    jobs = []
    for item in unique:
        d = item[0]
        path = media.BASE/'backup'/d
        if remote or not path.is_file() or sync.digest(path.read_bytes()) != d:
            jobs.append(item)
        if path.is_file() and sync.digest(path.read_bytes()) != d:
            path.rename(path.with_suffix('.bad'))
    with ThreadPoolExecutor(max_workers=8) as pool:
        for i,(item,raw) in enumerate(zip(jobs,pool.map(verify,jobs)),1):
            if i%500==0:
                print('checked', i, flush=True)
            if not raw:
                failed += 1
                continue
            path = media.BASE/'backup'/item[0]
            if not path.exists():
                media.atomic(path,raw)
    summary = dict(records=len(rows),objects=len(unique),unlinked=missing,retrying=retries,
                   remote_checked=len(jobs),failed=failed)
    print(summary, flush=True)
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    media.atomic(media.BASE/'manifests'/(stamp+'.json'),json.dumps(
        dict(bucket=sync.BUCKET,summary=summary,records=rows)).encode())
    if failed or missing or retries:
        raise SystemExit(1)


if __name__ == '__main__':
    logging.disable(logging.CRITICAL)
    audit('--remote' in sys.argv)

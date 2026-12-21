"""Committed image outbox. The worker never holds a business transaction during network I/O."""
import argparse
from contextlib import closing
import logging
import os
import re
import select
import sys
import time

import sync
import fetch

sys.path.insert(0, str(sync.ROOT / 'deploy/mercado/addons/meli_optimization/domain'))
import media_store as media

LOCK = "hashtext('mercado.cos.sync')"
DELAYS = (10, 30, 60, 180, 300, 900)


def inventory(cur):
    cur.execute((sync.HERE / 'inventory.sql').read_text())
    return {r[0]: sync.Row(*r) for r in cur.fetchall()}


def process(cur, cos, row, token):
    args = (row.company, row.digest, row.public)
    if token and not re.fullmatch('[0-9a-f]{32}', token):
        raise ValueError('Invalid token')
    cur.execute("""SELECT object_key FROM mercado_cos_object
        WHERE company_id=%s AND digest=%s AND public=%s AND bucket=%s""", (*args, sync.BUCKET))
    known = cur.fetchone()
    if known:
        if known[0] != sync.keys(row)['original']:
            raise ValueError('Key mismatch')
        raw = fetch.fetch(cos, known[0], row.digest)
        if not row.public:
            sync.anonymous(known[0], row.digest, False)
    else:
        if token:
            raw = media.checked((media.BASE/'pending'/token).read_bytes(), row.digest)
        else:
            raw = sync.original(cur, row)
        sync.replicate(cur, cos, row, raw)
    media.atomic(media.cache(row.company, row.digest), raw)
    backup = media.BASE/'backup'/row.digest
    if not backup.exists() or sync.digest(backup.read_bytes()) != row.digest:
        media.atomic(backup, raw)
    # Publish link and acknowledge queue in one statement. Never release a
    # local file if the database has not durably accepted the association.
    cur.execute("""WITH saved AS (
        INSERT INTO mercado_cos_link VALUES(%s,%s,%s,%s)
        ON CONFLICT(artifact_id) DO UPDATE SET public=excluded.public
        WHERE mercado_cos_link.digest=excluded.digest
        AND mercado_cos_link.company_id=excluded.company_id RETURNING artifact_id
    ), done AS (
        DELETE FROM mercado_cos_queue WHERE artifact_id IN (SELECT artifact_id FROM saved)
        AND token=%s RETURNING token
    ) SELECT (SELECT count(*) FROM saved),(SELECT count(*) FROM done)""",
        (row.id,*args,token))
    if cur.fetchone() != (1, int(bool(token))):
        raise ValueError('Link mismatch')
    if token:
        (media.BASE/'pending'/token).unlink(missing_ok=True)


def drain(cur, reconcile=False):
    cur.execute("SELECT artifact_id,token,attempts FROM mercado_cos_queue WHERE due<=now() ORDER BY due LIMIT 50")
    todo = cur.fetchall()
    if not todo and not reconcile:
        return 0
    rows = inventory(cur)
    if reconcile:
        cur.execute("""SELECT a.id,l.public FROM meli_optimization_artifact a
            LEFT JOIN mercado_cos_link l ON a.id=l.artifact_id
            WHERE NOT EXISTS (SELECT 1 FROM mercado_cos_queue q WHERE q.artifact_id=a.id)""")
        todo.extend([(aid,None,0) for aid,pub in cur.fetchall()
                     if aid in rows and pub != rows[aid].public][:50])
    if not todo:
        return 0
    cos = sync.client()
    failed = 0
    for aid,token,attempts in todo:
        try:
            process(cur, cos, rows[aid], token)
            print('verified', aid, flush=True)
        except Exception as exc:
            failed += 1
            delay = DELAYS[min(attempts,len(DELAYS)-1)]
            cur.execute("""UPDATE mercado_cos_queue SET attempts=attempts+1,last_error=%s,
                due=now()+%s*interval '1 second' WHERE artifact_id=%s AND token=%s""",
                (type(exc).__name__,delay,aid,token))
            print('retry', aid, type(exc).__name__, delay, flush=True)
            if isinstance(exc, PermissionError):
                raise
    print('processed',len(todo),'failed',failed,flush=True)
    return len(todo)


def trim_cache():
    files = sorted((media.BASE/'cache'/'1').glob('*'),key=lambda p:p.stat().st_mtime,reverse=True)
    total = 0
    for path in files:
        if not re.fullmatch('[a-f0-9]{64}',path.name):
            continue
        st = path.stat()
        total += st.st_size
        if total > 10*1024**3 or time.time()-st.st_mtime > 30*86400:
            path.unlink(missing_ok=True)


def run(loop):
    with closing(sync.connect()) as db, db.cursor() as cur:
        if loop:
            cur.execute("LISTEN mercado_image_ready")
        while True:
            cur.execute("SELECT pg_try_advisory_lock("+LOCK+")")
            count = 0
            if cur.fetchone()[0]:
                try:
                    count = drain(cur, reconcile=not loop)
                finally:
                    cur.execute("SELECT pg_advisory_unlock("+LOCK+")")
            if not loop:
                trim_cache()
                return
            if count < 50 and not db.notifies:
                select.select([db],[],[],10)
            db.poll()
            db.notifies.clear()


if __name__ == '__main__':
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser()
    parser.add_argument('--listen', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    run(args.listen)

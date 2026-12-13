"""Recover missing bytea copies only, preserving all immutable artifact metadata."""
import argparse
import base64
from contextlib import closing
import logging
import primary
from primary import media, sync


def restore(apply):
    with closing(sync.connect()) as db, db.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock("+primary.LOCK+")")
        if not cur.fetchone()[0]:
            raise SystemExit('Upload service busy')
        mode = (media.BASE/'mercado.mode').read_text().strip()
        if apply and mode != 'dual':
            raise SystemExit("Use dual mode and pause producers before restoring")
        cur.execute("""SELECT a.id,a.company_id,a.digest,o.object_key FROM meli_optimization_artifact a
            LEFT JOIN mercado_cos_link l ON l.artifact_id=a.id AND l.company_id=a.company_id AND l.digest=a.digest
            LEFT JOIN mercado_cos_object o ON o.company_id=l.company_id AND o.digest=l.digest
            AND o.public=l.public AND o.bucket=%s
            WHERE a.data IS NULL AND a.company_id=1 AND a.mime_type IN ('image/jpeg','image/webp','image/png')""",
                    (sync.BUCKET,))
        records = cur.fetchall()
        print('missing database copies',len(records))
        for aid,company,digest,key in records:
            try:
                raw = media.read(cur,aid,company,digest)
            except OSError:
                raw = media.checked((media.BASE/'backup'/digest).read_bytes(),digest)
            if apply:
                cur.execute("""UPDATE meli_optimization_artifact SET data=%s
                    WHERE id=%s AND company_id=%s AND digest=%s AND data IS NULL""",
                    (base64.b64encode(raw),aid,company,digest))
                if cur.rowcount != 1:
                    raise RuntimeError('Record changed')
        print('restored' if apply else 'verified only',len(records))


if __name__ == '__main__':
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    restore(parser.parse_args().apply)

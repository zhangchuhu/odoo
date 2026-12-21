"""Bounded parallel backfill. A single uploader owns each digest per run."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
import argparse
import logging
import threading
import time

import sync

local = threading.local()


def copy_group(db, group, known, stop):
    if stop.is_set():
        return 0
    if not hasattr(local, "cos"):
        local.cos = sync.client()
    with db.cursor() as cur:
        row = group[0]
        identity = row.company, row.digest, row.public
        for item in group:
            raw = sync.original(cur, item)
            if item == row and identity not in known:
                for attempt in range(3):
                    try:
                        sync.replicate(cur, local.cos, row, raw)
                        break
                    except PermissionError:
                        stop.set()
                        raise
                    except ValueError:
                        raise
                    except Exception:
                        if attempt == 2:
                            raise
                        time.sleep(2 ** attempt)
            cur.execute("""INSERT INTO mercado_cos_link VALUES(%s,%s,%s,%s)
                ON CONFLICT(artifact_id) DO UPDATE SET public=excluded.public
                WHERE mercado_cos_link.digest=excluded.digest
                AND mercado_cos_link.company_id=excluded.company_id""", (item.id, *identity))
            if cur.rowcount != 1:
                raise ValueError("Link mismatch")
    return len(group)


def run(limit, jobs):
    with closing(sync.connect()) as db, db.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(hashtext('mercado.cos.sync'))")
        if not cur.fetchone()[0]:
            raise SystemExit("Sync already running")
        cur.execute((sync.HERE / 'inventory.sql').read_text())
        rows = [sync.Row(*x) for x in cur.fetchall()]
        cur.execute("SELECT company_id,digest,public FROM mercado_cos_object WHERE bucket=%s", (sync.BUCKET,))
        known = set(cur.fetchall())
        cur.execute("SELECT artifact_id,company_id,digest,public FROM mercado_cos_link")
        linked = set(cur.fetchall())
        groups = defaultdict(list)
        pending = [r for r in rows if (r.id,r.company,r.digest,r.public) not in linked][:limit]
        for r in pending:
            groups[r.company,r.digest,r.public].append(r)
        if not groups:
            print("All linked")
            return
        sync.probe(sync.client())
        print(f"pending={len(pending)} groups={len(groups)}", flush=True)
        stop = threading.Event()
        count = errors = 0
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = {pool.submit(copy_group, db, group, known, stop): group[0].id for group in groups.values()}
            for num, f in enumerate(as_completed(futures), 1):
                try:
                    count += f.result()
                except Exception as exc:
                    errors += 1
                    print('failed', futures[f], type(exc).__name__, flush=True)
                    if errors >= 5 or stop.is_set():
                        stop.set()
                        break
                if num % 100 == 0:
                    print(f"verified={count}/{len(pending)}", flush=True)
        print(f"verified={count} errors={errors}")
        if errors or count != len(pending):
            raise SystemExit(1)


if __name__ == '__main__':
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser()
    parser.add_argument('--limit', type=int)
    parser.add_argument('--jobs', type=int, default=6, choices=range(1,13))
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error('Positive limit required')
    run(args.limit, args.jobs)

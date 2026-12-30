"""Periodic source binding on the Mac. Reads Mercado only. Dry-run by default."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from configparser import ConfigParser
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import sys
import time

from . import db_target

ROOT = Path(__file__).resolve().parents[3]
STATE = ROOT / '.local/garment-autobind.json'


def run(args):
    path = ROOT / '.local/odoo.conf'
    conf = ConfigParser(interpolation=None)
    conf.read(path)
    options = conf['options']
    db_target.probe(options)
    sys.path.insert(0, str(ROOT))
    import odoo
    from odoo.orm.registry import Registry
    odoo.tools.config.parse_config(['-c', str(path), '--no-http', '--max-cron-threads=0',
                                   '--logfile', str(ROOT / '.local/garment-autobind-odoo.log')])
    registry = Registry('mercado')
    from odoo.addons.meli_optimization.models.garment_source import bind_source

    with registry.cursor() as cr:
        db_target.check_cursor(cr, options)
        # Only discover IDs here. The submitting editor must still have access
        # to the specific gallery, images and store at the time of the write.
        cr.execute("""
            SELECT g.id, g.current_version_id, j.submitted_by
              FROM meli_optimization_garment g
              JOIN meli_optimization_case c ON c.id=g.upload_case_id AND c.company_id=g.company_id
              JOIN meli_optimization_detail_link j ON j.id=g.last_collect_id AND j.company_id=g.company_id
             WHERE g.company_id=1 AND g.platform='mercado-libre-mx' AND NOT c.collection_archived
               AND j.state='done' AND j.destination='garment' AND j.garment_id=g.id AND j.submitted_by>1
               AND NOT EXISTS (SELECT 1 FROM meli_optimization_garment_binding b
                                WHERE b.garment_id=g.id AND b.item_id=g.item_key AND b.company_id=g.company_id)
             ORDER BY g.id DESC
        """)
        rows = cr.fetchall()

    def process(row):
        gid, version, actor = row
        try:
            with registry.cursor() as cr:
                db_target.check_cursor(cr, options)
                env = odoo.api.Environment(cr, actor, dict(allowed_company_ids=[1]))
                ui = env['meli.optimization.case']
                if ui._garment_for_edit(gid).current_version_id.id != version:
                    return 'changed'
                outcome = bind_source(ui, gid, apply=args.apply)
                if outcome != 'bound':
                    cr.rollback()
                return outcome
        except Exception as exc:
            # Rollback is automatic. Never write raw platform messages or credentials.
            return 'error_' + type(exc).__name__

    cache = json.loads(STATE.read_text()) if args.apply and STATE.exists() else {}
    now = time.time()
    pending = [row for row in rows if (not args.ids or row[0] in args.ids)
               and (args.ids or cache.get(str(row[1]), 0) <= now)]
    failures = 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for (gid, version, _), result in zip(pending, pool.map(process, pending[:args.limit])):
            print(datetime.now(timezone.utc).isoformat(), gid, version, result, flush=True)
            if result.startswith('error_'):
                failures += 1
            if args.apply:
                # A new version is immediately eligible. Avoid hammering the
                # platform for duplicate, ambiguous or externally owned items.
                delay = 900 if result.startswith('error_') or result in ('changed', 'patrol_busy') else 86400
                cache[str(version)] = time.time() + delay
                tmp = STATE.with_suffix('.tmp')
                tmp.write_text(json.dumps({k: v for k, v in cache.items() if v > now}))
                tmp.replace(STATE)
    return int(bool(failures))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--limit', type=int, default=12)
    parser.add_argument('--workers', type=int, choices=[1, 2, 3], default=1)
    parser.add_argument('ids', type=int, nargs='*')
    args = parser.parse_args()
    if args.limit < 1:
        parser.error('limit must be positive')
    with (ROOT / '.local/garment-autobind.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        return run(args)


if __name__ == '__main__':
    sys.exit(main())

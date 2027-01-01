"""Company-scoped gallery style queue. Run periodically on the image host."""
import argparse
from configparser import ConfigParser
import fcntl
import os
from pathlib import Path
import sys

from . import db_target
from .library_vision import inspect_gallery, observe, reconcile


def pending(env, after_id, limit):
    from odoo.addons.meli_optimization.models.library_style import enabled_companies
    if env.company.id not in enabled_companies(env):
        return []
    # Also pick up new imports from processes still running an older registry.
    env.cr.execute("""
        SELECT l.id FROM meli_optimization_library l
          JOIN meli_optimization_case c ON c.id=l.case_id AND c.company_id=l.company_id
         WHERE l.company_id=%s AND l.collection_archived IS NOT TRUE AND c.collection_archived IS NOT TRUE
           AND (l.style_review->>'source'='queued' OR (l.style_review IS NULL AND l.id>%s))
           AND COALESCE(l.style_review->>'retry_at','') <= to_char(now() AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI:SS')
           AND jsonb_typeof(l.payload->'images'->0)='object'
         ORDER BY l.id LIMIT %s
    """, [env.company.id, after_id, limit])
    return [row[0] for row in env.cr.fetchall()]


def process(registry, options, company_id, key):
    import odoo
    from odoo.addons.meli_optimization.models.library_style import enabled_companies

    def lookup(cr):
        db_target.check_cursor(cr, options)
        env = odoo.api.Environment(cr, odoo.SUPERUSER_ID, dict(allowed_company_ids=[company_id]))
        if company_id not in enabled_companies(env):
            return None
        return env['meli.optimization.library'].search([('company_id', '=', company_id), ('id', '=', key)])

    with registry.cursor() as cr:
        entry = lookup(cr)
        if not entry or (entry.style_review or {}).get('source') not in (None, 'queued'):
            return 'skipped'
        stamp = entry._style_stamp()
        try:
            inputs = inspect_gallery(entry)
        except Exception as exc:
            print(key, 'inputs', type(exc).__name__, flush=True)
            inputs = None
        cr.rollback()
    # The model never receives credentials or listing text. Do not hold a DB
    # transaction, row lock or cursor while the model runs.
    try:
        result = observe(*inputs) if inputs else None
        if result and result['certainty'] == 'uncertain':
            previous = {ref['index'] for ref in inputs[1]}
            with registry.cursor() as cr:
                entry = lookup(cr)
                if not entry or entry._style_stamp() != stamp:
                    return 'skipped'
                extra = inspect_gallery(entry, previous=previous)
                cr.rollback()
            if extra:
                result = reconcile(result, observe(*extra))
    except Exception as exc:
        print(key, 'observer', type(exc).__name__, flush=True)
        result = None
    with registry.cursor() as cr:
        entry = lookup(cr)
        if not entry:
            return 'skipped'
        if entry._apply_style_observation(stamp, result):
            return entry.style_review['category']
        return 'retry' if result is None else 'skipped'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--company', type=int, required=True)
    parser.add_argument('--after-id', type=int, required=True)
    args = parser.parse_args()
    if args.company <= 0 or args.after_id < 0:
        parser.error('invalid company or activation boundary')
    root = Path.cwd()
    conf = root / '.local/odoo.conf'
    config = ConfigParser(interpolation=None)
    config.read(conf)
    options = config['options']
    db_target.probe(options)
    sys.path.insert(0, str(root))
    import odoo
    from odoo.orm.registry import Registry
    odoo.tools.config.parse_config(['-c', str(conf), '--no-http', '--max-cron-threads=0',
                                    '--logfile', str(root / '.local/library-style-odoo.log')])
    registry = Registry('mercado')
    os.environ.setdefault('OPTIMIZATION_CODEX_HOME', str(Path.home() / '.local/state/optimization-codex-host/auth'))
    os.environ.setdefault('OPTIMIZATION_CODEX_PROXY', 'http://127.0.0.1:7897')
    with registry.cursor() as cr:
        db_target.check_cursor(cr, options)
        env = odoo.api.Environment(cr, odoo.SUPERUSER_ID, dict(allowed_company_ids=[args.company]))
        keys = pending(env, args.after_id, 10)
    for key in keys:
        try:
            print(key, process(registry, options, args.company, key), flush=True)
        except Exception as exc:
            print(key, 'writeback', type(exc).__name__, flush=True)


if __name__ == '__main__':
    with open('.local/library-style.lock', 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit(0)
        main()

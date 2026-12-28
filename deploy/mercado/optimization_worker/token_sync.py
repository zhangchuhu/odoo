"""Mac login agent and operator CLI. No OAuth exchanges are performed here."""
import argparse
from configparser import ConfigParser
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import sys

from . import db_target

ROOT = Path(__file__).resolve().parents[3]


def run(env, args):
    from odoo.addons.meli_token_sync import protocol
    stores = env['meli.independent.store']
    approved = stores.search([('company_id', '=', env.company.id), ('token_role', '=', 'replica')], order='id')
    if args.action == 'bind-local':
        row = stores.search([('id', '=', args.shop_id), ('company_id', '=', env.company.id)])
        row.ensure_one()
        row._bind_local(args.remote_id, args.expected_seller)
        print('Local mapping verified', row.id, args.remote_id)
        return 0
    if args.action == 'bind':
        if not args.shop_id or not args.remote_id:
            raise ValueError('specify local and remote store')
        row = stores.search([('id', '=', args.shop_id), ('company_id', '=', env.company.id)])
        row.ensure_one()
        if row.account_type != 'global':
            raise protocol.Failure('identity')
        key = str(args.remote_id)
        metadata = protocol.pull({key: -2}).get(key, {})
        with row._token_transaction() as current:
            if (current.state != 'connected' or current.token_role == 'source'
                    or (current.token_remote_id and current.token_remote_id != args.remote_id)
                    or metadata.get('id') != args.remote_id
                    or not protocol.matches(current._identity(), metadata)
                    or any(s != row and s.token_remote_id == args.remote_id for s in approved)):
                raise protocol.Failure('identity')
            if not current.token_role:
                current.write(dict(token_role='replica', token_remote_id=args.remote_id, token_enabled=False,
                                   token_binding=current._identity(), token_status='waiting'))
        print('Mapping verified', row.id, args.remote_id)
        return 0
    if args.shop_id:
        approved = approved.filtered(lambda s: s.id == args.shop_id)
    if not approved:
        raise protocol.Failure('no_mapping')
    if args.action == 'sync':
        approved._pull_stores(force=args.force)
    if args.action == 'sample':
        errors = 0
        for store in approved:
            try:
                with store._token_transaction(lock=False) as row:
                    if row.account_type == 'local':
                        if not args.shop_id or not env.su:
                            raise protocol.Failure('explicit_shop_required')
                        row._guard_local('replica')
                    if not row._usable() or row.refresh_token:
                        raise protocol.Failure('unavailable')
                    item = protocol.verify(row.access_token, row._identity(), sample=True)
                    print('verified', row.id, row.seller_id, item)
            except protocol.Failure as exc:
                print('failed', store.id, exc.code)
                errors += 1
        return int(bool(errors))
    action = args.action if args.action in ('enable', 'disable', 'check') else 'status'
    rows = stores.token_dashboard(action, args.shop_id)
    failures = 0
    for row in rows:
        if row['id'] in approved.ids:
            row.pop('history')
            print(json.dumps(row, ensure_ascii=False, default=str))
            failures += (row['status'] not in ('healthy', 'disabled') or
                         (action == 'check' and row['enabled'] and row['comparison'] != 'matched'))
    return int(bool(failures))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['status', 'sync', 'check', 'sample', 'bind', 'bind-local', 'enable', 'disable'])
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--shop-id', type=int)
    group.add_argument('--all', action='store_true')
    parser.add_argument('--expected-seller')
    parser.add_argument('--remote-id', type=int)
    parser.add_argument('--force', action='store_true')
    args = parser.parse_args()
    if args.action in ('bind', 'bind-local', 'enable', 'disable') and not args.shop_id:
        parser.error('explicit --shop-id required')
    if args.action == 'bind-local' and (not args.remote_id or not args.expected_seller):
        parser.error('explicit --remote-id and --expected-seller required')
    conf = ROOT / '.local/odoo.conf'
    options = ConfigParser(interpolation=None)
    options.read(conf)
    db_target.probe(options['options'])
    sys.path.insert(0, str(ROOT))
    import odoo
    from odoo.orm.registry import Registry
    odoo.tools.config.parse_config(['-c', str(conf), '--no-http', '--max-cron-threads=0'])
    with Registry('mercado').cursor() as cr:
        db_target.check_cursor(cr, options['options'])
        env = odoo.api.Environment(cr, odoo.SUPERUSER_ID, {})
        return run(env, args)


if __name__ == '__main__':
    try:
        with (ROOT / '.local/token-sync.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            print(datetime.now(timezone.utc).isoformat())
            sys.exit(main())
    except Exception as exc:
        print('Token sync failed:', type(exc).__name__, getattr(exc, 'code', ''), file=sys.stderr)
        sys.exit(2)

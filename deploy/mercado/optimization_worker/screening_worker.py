"""Advance one screening step at a time on the verified Mercado database."""
import argparse
from configparser import ConfigParser
import fcntl
from pathlib import Path
import sys
import time

from . import db_target

ROOT = Path(__file__).resolve().parents[3]
IDLE = 5


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--once', action='store_true')
    mode.add_argument('--serve', action='store_true')
    args = parser.parse_args()
    conf = ROOT / '.local/odoo.conf'
    options = ConfigParser(interpolation=None)
    options.read(conf)
    db_target.probe(options['options'])
    sys.path.insert(0, str(ROOT))
    import odoo
    from odoo.orm.registry import Registry
    odoo.tools.config.parse_config(['-c', str(conf), '--no-http', '--max-cron-threads=0'])
    registry = Registry('mercado')

    def step(claim=None):
        nonlocal registry
        registry = registry.check_signaling()
        with registry.cursor() as cr:
            db_target.check_cursor(cr, options['options'])
            ui = odoo.api.Environment(cr, odoo.SUPERUSER_ID, {})['meli.optimization.case']
            if claim:
                return ui._advance_screen_line(*claim)
            return ui._claim_screen_line(odoo.fields.Datetime.now())

    while True:
        claim = step()
        if claim:
            print(odoo.fields.Datetime.now(), step(claim), flush=True)
        if args.once:
            return
        if not claim:
            time.sleep(IDLE)


if __name__ == '__main__':
    try:
        with (ROOT / '.local/screening.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            main()
    except Exception as exc:
        print('Screening worker stopped', type(exc).__name__, file=sys.stderr)
        sys.exit(2)

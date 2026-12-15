#!/bin/sh
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/../../.." && pwd)
cd "$root"
export PYTHONPATH="$root/deploy/mercado${PYTHONPATH:+:$PYTHONPATH}"
.venv/bin/python -m optimization_worker.db_target
exec .venv/bin/python odoo-bin shell -c .local/odoo.conf -d mercado --no-http \
    --logfile="$root/.local/garment-finalize-worker.log" <<'PY'
import logging
import time
from itertools import cycle

from odoo.tools import config
from optimization_worker.db_target import check_cursor

check_cursor(env.cr, config)
env.cr.commit()
log = logging.getLogger('garment.finalize')
ui = env['meli.optimization.case']
kinds = cycle(('collect', 'upload'))
while True:
    idle = 0
    for _ in range(20):
        kind = next(kinds)
        try:
            env.cr.execute("SET LOCAL lock_timeout = '5s'")
            found = ui._garment_finalize_one(kind)
            env.cr.commit()
        except Exception as exc:
            env.cr.rollback()
            log.warning('Garment %s transaction rolled back: %s', kind, type(exc).__name__)
            found = False
        idle = 0 if found else idle + 1
        if idle == 2:
            time.sleep(5)
            break
PY

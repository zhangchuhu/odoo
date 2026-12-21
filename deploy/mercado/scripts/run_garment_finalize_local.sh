#!/bin/sh
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/../../.." && pwd)
cd "$root"
export PYTHONPATH="$root/deploy/mercado${PYTHONPATH:+:$PYTHONPATH}"
.venv/bin/python -m optimization_worker.db_target
exec .venv/bin/python odoo-bin shell -c .local/odoo.conf -d mercado --no-http \
    --logfile="$root/.local/garment-finalize-worker.log" <<'PY'
import time
from itertools import cycle

from odoo.addons.meli_optimization.models.garment_finalize import finalize_transaction
from odoo.tools import config
from optimization_worker.db_target import check_cursor

check_cursor(env.cr, config)
env.cr.commit()
ui = env['meli.optimization.case']
kinds = cycle(('collect', 'upload'))
while True:
    idle = 0
    for _ in range(20):
        found = finalize_transaction(ui, next(kinds))
        idle = 0 if found else idle + 1
        if idle == 2:
            time.sleep(5)
            break
PY

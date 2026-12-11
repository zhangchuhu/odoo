#!/bin/sh
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/../../.." && pwd)
cd "$root"
export PYTHONPATH="$root/deploy/mercado${PYTHONPATH:+:$PYTHONPATH}"
exec .venv/bin/python odoo-bin shell -c .local/odoo.conf -d mercado --no-http \
    --logfile="$root/.local/detail-link-worker.log" <<'PY'
from optimization_worker.detail_link_worker import run
run(env, '.local')
PY

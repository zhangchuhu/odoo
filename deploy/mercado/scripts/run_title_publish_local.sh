#!/bin/sh
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/../../.." && pwd)
cd "$root"
exec .venv/bin/python odoo-bin shell -c .local/odoo.conf -d mercado --no-http \
  --logfile="$root/.local/title-publish-odoo.log" <<'PY'
import ipaddress
from odoo.tools import config
if not ipaddress.ip_address(config['db_host']).is_loopback or env.cr.dbname != 'mercado':
    raise RuntimeError('Expected local Mercado deployment database')
env['meli.optimization.title.publication']._cron_process()
PY

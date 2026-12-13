"""Install only after the initial, browser-tested migration has passed."""
import os
import plistlib
from pathlib import Path
import subprocess
import sys
from contextlib import closing

from sync import BUCKET, HERE, ROOT, connect

label = 'local.odoo.cos-sync'
home = Path.home()
agent = home / 'Library/LaunchAgents' / (label + '.plist')
log = home / 'Library/Logs' / label
domain = f'gui/{os.getuid()}'
with closing(connect()) as db, db.cursor() as cur:
    cur.execute((HERE/'inventory.sql').read_text())
    required = {(i, c, d, pub) for i, c, d, mime, pub in cur.fetchall()}
    cur.execute("""SELECT artifact_id,company_id,digest,public FROM mercado_cos_link
                   JOIN mercado_cos_object USING(company_id,digest,public) WHERE bucket=%s""", (BUCKET,))
    if not required or required.difference(cur.fetchall()):
        raise SystemExit("Complete the verified sync first")
log.mkdir(mode=0o700, parents=True, exist_ok=True)
agent.parent.mkdir(parents=True, exist_ok=True)
options = dict(Label=label, ProgramArguments=[sys.executable, str(HERE/'sync.py'), 'sync',
                '--incremental', '--limit', '50'], WorkingDirectory=str(ROOT),
               StartInterval=300, RunAtLoad=True, StandardOutPath=str(log/'stdout.log'),
               StandardErrorPath=str(log/'stderr.log'))
with agent.open('xb') as out:
    plistlib.dump(options, out)
subprocess.run(['plutil','-lint',str(agent)],check=True)
subprocess.run(['launchctl','bootstrap',domain,str(agent)],check=True)

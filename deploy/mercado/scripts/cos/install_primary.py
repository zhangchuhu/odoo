"""Install Mac upload/repair/audit launch agents. Run from the live checkout after schema.sql."""
import os
from pathlib import Path
import plistlib
import subprocess
import sys
from contextlib import closing

from sync import ROOT, HERE, connect

os.umask(0o077)
agents = Path.home()/'Library/LaunchAgents'
base = ROOT/'.local/image-storage'
domain = f'gui/{os.getuid()}'
backup = base / 'previous'
backup.mkdir(parents=True, exist_ok=True)
with closing(connect()) as db, db.cursor() as cur:
    cur.execute("SELECT count(*) FROM mercado_cos_queue")
    print("outstanding", cur.fetchone()[0])


def install(name, args, **when):
    label = 'local.odoo.cos-' + name
    agent = agents / (label + '.plist')
    logs = base / 'logs'
    logs.mkdir(exist_ok=True)
    options = dict(Label=label, WorkingDirectory=str(ROOT), ThrottleInterval=10,
                   ProgramArguments=[sys.executable, str(HERE/args[0]), *args[1:]],
                   StandardOutPath=str(logs/(name+'.log')),
                   StandardErrorPath=str(logs/(name+'.err')), **when)
    data = plistlib.dumps(options)
    if agent.exists() and agent.read_bytes() != data:
        old = plistlib.loads(agent.read_bytes())
        if old['Label'] != label or old.get('WorkingDirectory') != str(ROOT):
            raise SystemExit('Unexpected agent ownership')
        if not (backup/agent.name).exists():
            (backup/agent.name).write_bytes(agent.read_bytes())
    tmp = agent.with_suffix('.new')
    tmp.write_bytes(data)
    subprocess.run(['plutil','-lint',str(tmp)],check=True)
    if subprocess.run(['launchctl','print',domain+'/'+label],capture_output=True).returncode == 0:
        subprocess.run(['launchctl','bootout',domain+'/'+label],check=True)
    tmp.replace(agent)
    subprocess.run(['launchctl','bootstrap',domain,str(agent)],check=True)


install('sync',['primary.py'],StartInterval=300,RunAtLoad=True)
install('upload',['primary.py','--listen'],KeepAlive=True,RunAtLoad=True)
install('audit',['audit.py'],StartCalendarInterval=dict(Hour=3,Minute=15))
install('verify',['audit.py','--remote'],StartCalendarInterval=dict(Weekday=0,Hour=4,Minute=20))

"""Install the per-user macOS agent for the local Odoo detail-link queue."""
from pathlib import Path
import os
import plistlib
import subprocess


def install():
    root = Path(__file__).resolve().parents[3]
    label = 'local.odoo.optimization-detail-link'
    plist = Path.home()/'Library/LaunchAgents'/(label+'.plist')
    script = root/'deploy/mercado/scripts/run_detail_link_local.sh'
    data = dict(Label=label, WorkingDirectory=str(root), ProgramArguments=[str(script)],
                KeepAlive=True, RunAtLoad=True, ThrottleInterval=15,
                StandardErrorPath=str(root/'.local/detail-link-agent.log'))
    plist.parent.mkdir(parents=True, exist_ok=True)
    domain = f'gui/{os.getuid()}'
    if subprocess.run(['launchctl','print',domain+'/'+label],capture_output=True).returncode == 0:
        subprocess.run(['launchctl','bootout',domain+'/'+label],check=True)
    plist.write_bytes(plistlib.dumps(data))
    subprocess.run(['launchctl','bootstrap',domain,str(plist)],check=True)


if __name__ == '__main__':
    install()

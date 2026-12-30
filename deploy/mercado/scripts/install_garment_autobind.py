"""Install a periodic source check without restarting the image or collection services."""
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile


def install():
    root = Path(__file__).resolve().parents[3]
    label = 'local.odoo.garment-autobind'
    plist = Path.home() / 'Library/LaunchAgents' / (label + '.plist')
    log = str(root / '.local/garment-autobind.log')
    data = dict(Label=label, WorkingDirectory=str(root),
                ProgramArguments=[str(root / '.venv/bin/python'), '-m',
                                  'optimization_worker.garment_autobind', '--apply'],
                EnvironmentVariables=dict(PYTHONPATH=str(root / 'deploy/mercado'), MELI_NODE_ROLE='replica'),
                RunAtLoad=True, StartInterval=300, StandardOutputPath=log, StandardErrorPath=log)
    plist.parent.mkdir(parents=True, exist_ok=True)
    if plist.exists():
        old = plistlib.loads(plist.read_bytes())
        if old.get('Label') != label or old.get('WorkingDirectory') != str(root):
            raise SystemExit('Unexpected source binding agent ownership')
    domain = f'gui/{os.getuid()}'
    service = domain + '/' + label
    loaded = subprocess.run(['launchctl', 'print', service], capture_output=True).returncode == 0
    if loaded and not plist.exists():
        raise SystemExit('Loaded agent has no matching plist')
    with tempfile.NamedTemporaryFile(dir=plist.parent, delete=False) as f:
        tmp = Path(f.name)
        plistlib.dump(data, f)
    try:
        subprocess.run(['plutil', '-lint', str(tmp)], check=True)
        if loaded:
            subprocess.run(['launchctl', 'bootout', service], check=True)
        tmp.replace(plist)
        subprocess.run(['launchctl', 'bootstrap', domain, str(plist)], check=True)
    finally:
        tmp.unlink(missing_ok=True)


if __name__ == '__main__':
    install()

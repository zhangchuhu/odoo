"""Manage the serial screening job."""
import os
from pathlib import Path
import plistlib
import subprocess
import sys

LABEL = 'local.odoo.mercado-screening'
ROOT = Path(__file__).resolve().parents[3]


def build_plist(root):
    return plistlib.dumps({
        'Label': LABEL,
        'ProgramArguments': [str(root / '.venv/bin/python'), '-m', 'optimization_worker.screening_worker', '--serve'],
        'WorkingDirectory': str(root),
        'EnvironmentVariables': {'PYTHONPATH': str(root / 'deploy/mercado'),
                                 'PATH': '/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin'},
        'RunAtLoad': True, 'KeepAlive': True, 'ThrottleInterval': 10, 'Umask': 0o077,
        'StandardOutPath': str(root / '.local/screening.log'),
        'StandardErrorPath': str(root / '.local/screening-errors.log'),
    })


def main():
    if sys.argv[1:] not in (['install'], ['stop']):
        raise SystemExit('Expected install or stop')
    domain = 'gui/' + str(os.getuid())
    path = Path.home() / 'Library/LaunchAgents' / (LABEL + '.plist')
    target = domain + '/' + LABEL
    if subprocess.run(['launchctl', 'print', target], capture_output=True).returncode == 0:
        subprocess.run(['launchctl', 'bootout', target], check=True)
    if sys.argv[1] == 'install':
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(build_plist(ROOT))
        subprocess.run(['launchctl', 'bootstrap', domain, str(path)], check=True)
    elif path.exists():
        path.unlink()


if __name__ == '__main__':
    main()

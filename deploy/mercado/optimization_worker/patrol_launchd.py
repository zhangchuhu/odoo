"""Generate role-specific launch agents without installing or loading them."""
from pathlib import Path
import plistlib


def build_plist(root: Path, role: str) -> bytes:
    if role not in ('scan', 'publish') or not root.is_absolute():
        raise ValueError('Expected an absolute checkout path and scan or publish')
    name = f'patrol-{role}'
    return plistlib.dumps({
        'Label': 'local.odoo.mercado-' + name,
        'ProgramArguments': [str(root / '.venv/bin/python'), '-m', 'optimization_worker.patrol_worker',
                             '--serve', '--role', role],
        'WorkingDirectory': str(root),
        'EnvironmentVariables': {'PYTHONPATH': str(root / 'deploy/mercado'),
                                 'PATH': '/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin'},
        'RunAtLoad': True, 'KeepAlive': True, 'ThrottleInterval': 10, 'Umask': 0o077,
        'StandardOutPath': str(root / f'.local/{name}.log'),
        'StandardErrorPath': str(root / f'.local/{name}-errors.log'),
    })

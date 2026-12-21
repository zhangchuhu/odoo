"""Read-only randomized input challenge, not an image-tool or write probe."""
import json
import os
import secrets
import subprocess
import tempfile
import time
from pathlib import Path
from PIL import Image, ImageDraw
from .collection_model import collection_model_args
from .text_host import proxy_environment

COLORS = {'RED': (255, 0, 0), 'GREEN': (0, 255, 0), 'BLUE': (0, 0, 255), 'YELLOW': (255, 255, 0)}

def multimodal_capability_adapter(codex_home, proxy, *, timeout=25, run_probe=None, now=time.time):
    """Fresh image-input proof only; not proof of image tools or writeback."""
    if type(timeout) not in (int, float) or not 1 <= timeout <= 25:
        raise ValueError('Invalid capability probe timeout')
    run = run_probe or probe_multimodal
    def probe(nonce):
        ok = run(codex_home, proxy, timeout=timeout) is True
        return {'nonce': nonce, 'observed_at': now(), 'ok': ok}
    return probe

def _event_summary(output):
    """Only allow known event names through, including partial output on timeout."""
    last, errors, reconnects = None, 0, 0
    if isinstance(output, (bytes, str)):
        for line in output[-65536:].splitlines():
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                continue
            kind = event.get('type') if isinstance(event, dict) else None
            if kind == 'error':
                errors += 1
                message = event.get('message')
                if isinstance(message, str) and message.lower().startswith('reconnecting'):
                    reconnects += 1
            elif kind in ('thread.started', 'turn.started', 'item.started', 'item.completed',
                          'turn.completed', 'turn.failed'):
                last = kind
    return dict(last_event=last, error_events=errors, reconnect_events=reconnects)


def probe_multimodal(codex_home, proxy, *, runner=None, timeout=90, diagnostic=None):
    started = time.monotonic()
    report = dict(event='vision_probe', reason='configuration', process_ms=None, exit_code=None)
    output = None
    try:
        if (type(timeout) not in (int, float) or not 1 <= timeout <= 120
                or not Path(codex_home).is_absolute() or not Path(codex_home).is_dir()):
            return False
        report['timeout_ms'] = round(timeout * 1000)
        env = {k: os.environ[k] for k in ('PATH','HOME','TMPDIR','LANG','LC_ALL') if k in os.environ}
        report['reason'] = 'proxy_configuration'
        env.update(proxy_environment(proxy))
        env['CODEX_HOME'] = codex_home
        report['reason'] = 'challenge_io'
        with tempfile.TemporaryDirectory(prefix='codex-vision-probe-') as directory:
            path, answer = Path(directory)/'challenge.png', Path(directory)/'answer.txt'
            sequence = [secrets.choice(list(COLORS)) for _ in range(6)]
            img = Image.new('RGB', (240, 40))
            draw = ImageDraw.Draw(img)
            for index, color in enumerate(sequence):
                draw.rectangle((40*index, 0, 40*index+39, 39), fill=COLORS[color])
            img.save(path)
            prompt = ('The attached image has six solid color vertical bands. Read them left to right. '
                      'Reply only with six uppercase English color names separated by spaces; use RED, GREEN, BLUE, YELLOW. '
                      'Do not use any tools.')
            command = ['codex', 'exec', '--json', '--ignore-user-config', *collection_model_args(),
                       '--disable', 'shell_tool', '--disable', 'unified_exec', '--sandbox', 'read-only',
                       '--skip-git-repo-check', '--ephemeral', '-C', directory,
                       '--image', str(path), '--output-last-message', str(answer), '-']
            report['reason'] = 'process_start'
            launch = time.monotonic()
            try:
                proc = (runner or subprocess.run)(
                    command, input=prompt, text=True, errors='replace', stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, env=env, timeout=timeout, check=False)
            except subprocess.TimeoutExpired as exc:
                report['reason'] = 'process_timeout'
                output = exc.output
                return False
            finally:
                report['process_ms'] = round((time.monotonic() - launch) * 1000)
            output = proc.stdout
            report['exit_code'] = proc.returncode
            report['reason'] = 'answer_io'
            if proc.returncode != 0:
                reason = 'process_exit'
            elif not answer.is_file():
                reason = 'answer_missing'
            elif answer.stat().st_size > 200:
                reason = 'answer_oversize'
            else:
                try:
                    text = answer.read_text(encoding='utf-8').strip()
                except UnicodeDecodeError:
                    reason = 'answer_encoding'
                else:
                    reason = 'ok' if text == ' '.join(sequence) else ('answer_mismatch' if text else 'answer_empty')
            report['reason'] = 'cleanup'
        report['reason'] = reason
        return reason == 'ok'
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return False
    finally:
        if diagnostic is not None:
            try:
                report['elapsed_ms'] = round((time.monotonic() - started) * 1000)
                diagnostic({**report, **_event_summary(output)})
            except Exception:
                # Diagnostics must never affect the admission decision.
                pass

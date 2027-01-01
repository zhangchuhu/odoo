"""Supervise image task claims and a capability-checked Codex host."""
import os
import json
import re
import plistlib
import signal
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from .keyword_worker_service import ServiceLock, codex_ready
from .host_session import SessionProvider, SessionStore
from .runtime import Worker
from .client import Client
from .research_service import UnknownRetryPoll
from .research_launchd import _private_source
from .styling_service import start_styling

def image_error_event(stage, exc, *, task_id=None, epoch=None):
    from .client import APIError
    return {'at': datetime.now(timezone.utc).isoformat(), 'stage': stage,
            'code': 'odoo_request_failed' if isinstance(exc, APIError) else 'worker_error',
            'http_status': exc.status if isinstance(exc, APIError) else None,
            'task_id': task_id, 'lease_epoch': epoch, 'exception_type': type(exc).__name__}

def image_diagnostic(stage, code, claim, exc):
    messages = {'claim_succeeded': '任务领取成功', 'claim_error': '任务领取请求失败',
                'lease_renewed': '任务租约续期成功', 'lease_rejected': '任务租约已失效或被拒绝',
                'lease_renewal_error': '任务租约续期请求失败',
                'image_capability_unavailable': '图片宿主能力不可用，等待恢复',
                'image_checkpoint_invalid': '原图片文件或记录校验失败，已暂停自动重试',
                'image_recovered': '已恢复原图片任务',
                'image_recovery_blocked': '图片断点校验或续接失败，已保留原记录',
                'image_result_unknown': '图片生成结果未确认，原任务将重新排队'}
    print(json.dumps({'at': datetime.now(timezone.utc).isoformat(), 'stage': stage, 'code': code,
        'request_id': claim.get('request_id') if claim else None,
        'task_id': claim.get('id') if claim else None, 'lease_epoch': claim.get('lease_epoch') if claim else None,
        'http_status': getattr(exc, 'status', None), 'exception_type': type(exc).__name__ if exc else None,
        'message': messages.get(code, '图片任务执行异常')},
        ensure_ascii=False), flush=True)


class HostBackoff:
    def __init__(self, *, clock=time.monotonic, delay=60):
        self.clock = clock
        self.delay = delay
        self.until = 0

    def ready(self):
        return self.clock() >= self.until

    def record(self, outcome):
        if outcome == 'no_progress':
            self.until = self.clock() + self.delay
            print('image_host_no_progress: retrying after 60 seconds', flush=True)
        else:
            self.until = 0


def review_parked(store, record):
    if record.get('phase') != 'host_pending' or record.get('pending') or record.get('recovery_pending'):
        return False
    try:
        local = store.inspect(record['request_id'])
        return (not local.get('retired') and local.get('state') == 'waiting' and
                local.get('reason') in ('candidate_qc_unsettled', 'best_of_budget_review_required', 'target_color_unconfirmed'))
    except (KeyError, ValueError):
        return False


def build_worker(client, journal, host, *, lane_lock=None):
    from .image_recovery import resume_image
    lane_lock = lane_lock or threading.Lock()
    next_scan = 0

    def resume(journal):
        nonlocal next_scan
        if time.monotonic() < next_scan or not lane_lock.acquire(blocking=False):
            return False
        try:
            next_scan = time.monotonic() + 20
            return resume_image(client, journal, store, image_diagnostic)
        except Exception as exc:
            # Do not block normal claims on an unavailable recovery endpoint.
            print(json.dumps(image_error_event('image_recovery', exc)), flush=True)
            return False
        finally:
            lane_lock.release()

    store = SessionStore(host, client.identity)
    return Worker(client, journal, providers={'image.generate': SessionProvider(store)},
                  capabilities=('image.generate',), park=lambda record: review_parked(store, record),
                  maintain_active_leases=True, diagnostic=image_diagnostic, resume_waiting=resume)


class ImageReadiness:
    """The host probes serially. The claim thread reports even during a slow probe."""
    def __init__(self, probe, *, clock=time.monotonic):
        self.probe = probe
        self.clock = clock
        self.state = 'checking'
        self.delay = 60
        self.next_probe = 0
        self.last_sent = None
        self.next_report = 0

    def is_set(self):
        return self.state == 'ready'

    def _defer(self):
        self.state = 'unavailable'
        self.next_probe = self.clock() + self.delay
        print(json.dumps({'stage': 'image_capability_probe', 'code': 'waiting_for_image_host',
                          'retry_seconds': self.delay, 'at': datetime.now(timezone.utc).isoformat()}), flush=True)
        self.delay = min(900, 2 * self.delay)

    def tick(self):
        if self.is_set() or self.clock() < self.next_probe:
            return
        self.state = 'checking'
        try:
            passed = self.probe()
        except Exception as exc:
            print(json.dumps(image_error_event('image_capability_probe', exc)), flush=True)
            passed = False
        if passed:
            self.delay = 60
            self.state = 'ready'
            print('image_host_ready', flush=True)
        else:
            self._defer()

    def observe(self, outcome):
        if outcome in ('capability_missing', 'unavailable') and self.is_set():
            self._defer()

    def report(self, send):
        state = self.state
        if self.last_sent != state or self.clock() >= self.next_report:
            send(state)
            self.last_sent = state
            self.next_report = self.clock() + 30


def claim_loop(worker, stop, retry_poll=None, *, ready, health=None):
    while not stop.is_set():
        if health is not None:
            try:
                health.report(worker.client.image_host_heartbeat)
            except Exception as exc:
                print(json.dumps(image_error_event('image_heartbeat', exc)), flush=True)
        try:
            if retry_poll is not None:
                retry_poll.tick()
            worker.once(allow_claim=ready())
        except Exception as exc:
            print(json.dumps(image_error_event('claim_or_heartbeat', exc), ensure_ascii=False), flush=True)
        stop.wait(5)

def start_claimant(worker, stop, retry_poll, ready, *, report_health):
    """Begin lease renewal even while the shared image probe is running."""
    thread = threading.Thread(target=claim_loop, args=(worker, stop, retry_poll),
                              kwargs={'ready': ready.is_set, 'health': ready if report_health else None}, daemon=True)
    thread.start()
    return thread

def probe_image_host():
    if not codex_ready():
        image_diagnostic('image_capability_probe', 'image_capability_unavailable', None, None)
        return False
    return verify_image_tool(Path(os.environ['OPTIMIZATION_CODEX_HOME']))


def verify_image_tool(home, *, runner=subprocess.run):
    """Exercise native image generation and verify a fresh decodable PNG."""
    from PIL import Image
    from .text_host import proxy_environment
    home = Path(home)
    generated = home / 'generated_images'
    before = {p for p in generated.glob('*/*.png') if p.is_file()}
    try:
        with tempfile.TemporaryDirectory(prefix='optimization-image-probe-') as cwd:
            env = {k: os.environ[k] for k in ('PATH', 'TMPDIR', 'LANG', 'LC_ALL') if k in os.environ}
            env.update(HOME=cwd, CODEX_HOME=str(home))
            proxy = os.environ.get('OPTIMIZATION_CODEX_PROXY', '')
            env.update(proxy_environment(proxy))
            if proxy:
                env['ALL_PROXY'] = proxy
            result = runner(['codex', 'exec', '--ignore-user-config', '-c', 'cli_auth_credentials_store="file"',
                '--sandbox', 'read-only', '--skip-git-repo-check', '--json', '-C', cwd,
                'Use the available image generation tool to create one small solid blue test image.'],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=240, check=False)
        if result.returncode != 0:
            from .image_host import codex_error, diagnostic
            code, message = codex_error((getattr(result, 'stderr', '') or '') + '\n' + (getattr(result, 'stdout', '') or ''))
            diagnostic('image_capability_probe', code, None, 'probe', exit_code=result.returncode, message=message)
            return False
        events = [json.loads(line) for line in result.stdout.splitlines()]
        ids = [e.get('thread_id') for e in events if e.get('type') == 'thread.started']
        if len(ids) != 1 or not isinstance(ids[0], str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', ids[0]):
            from .image_host import diagnostic
            diagnostic('image_capability_probe', 'probe_thread_missing', None, 'probe', message='能力检查未返回有效线程标识')
            return False
        for path in set((generated / ids[0]).glob('*.png')) - before:
            if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 25_000_000:
                continue
            with Image.open(path) as image:
                if image.format != 'PNG' or image.width * image.height > 40_000_000:
                    continue
                image.verify()
            return True
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        from .image_host import diagnostic
        diagnostic('image_capability_probe', 'probe_exception', None, 'probe', message=type(exc).__name__)
        return False
    from .image_host import diagnostic
    diagnostic('image_capability_probe', 'probe_image_missing', None, 'probe', message='能力检查未生成可验证图片')
    return False


def production_probe():
    # No native image_gen executor/callback exists in the independent process.
    return False


def plist_bytes(root, private):
    root, private = Path(root), Path(private)
    if not root.is_absolute() or not private.is_absolute():
        raise ValueError('Absolute paths required')
    return plistlib.dumps({'Label': 'local.odoo.optimization-image-worker',
        'ProgramArguments': [str(root / '.venv/bin/python'), '-m', 'optimization_worker.image_service'],
        'WorkingDirectory': str(root), 'EnvironmentVariables': {'PATH': '/opt/homebrew/bin:/usr/bin:/bin',
        'PYTHONPATH': str(root / 'deploy/mercado')}, 'RunAtLoad': True, 'KeepAlive': True,
        'ThrottleInterval': 60, 'StandardOutPath': str(private / 'image-worker.stdout.log'),
        'StandardErrorPath': str(private / 'image-worker.stderr.log')})


def claim_if_ready(worker, capability_probe):
    try:
        ready = callable(capability_probe) and capability_probe() is True
    except Exception:
        ready = False
    if not ready:
        return 'image_generation_unavailable'
    return worker.once()


IMAGE_CONCURRENCY = 3


class ImageLane:
    """One claimant, journal and host per lane. Lane zero resumes pre-upgrade work."""
    def __init__(self, private, index):
        suffix = f'-{index + 1}' if index else ''
        self.journal = str(private / f'image-worker{suffix}.sqlite')
        self.host = str(private / f'image-host{suffix}.sqlite')
        self.backoff = HostBackoff()
        self.future = None

    def start(self, client, stop, ready, retry_poll=None):
        from .image_host import recover_interrupted
        self.store = SessionStore(self.host, client.identity)
        recover_interrupted(self.store)
        self.store.action_lock = threading.Lock()
        worker = build_worker(client, self.journal, self.host, lane_lock=self.store.action_lock)
        self.thread = start_claimant(worker, stop, retry_poll, ready, report_health=retry_poll is not None)


def pump_images(lanes, pool, ready, run, client):
    # Drain completions first so a capability failure gates all new dispatches.
    for lane in lanes:
        if lane.future is not None and lane.future.done():
            try:
                outcome = lane.future.result()
            except Exception as exc:
                from .image_host import recover_interrupted
                print(json.dumps(image_error_event('image_host', exc)), flush=True)
                # Fence an ambiguous invocation only after this lane's host has exited.
                recover_interrupted(lane.store)
                outcome = 'no_progress'
            lane.future = None
            ready.observe(outcome)
            lane.backoff.record(outcome)
    if ready.is_set():
        for lane in lanes:
            if lane.future is None and lane.backoff.ready():
                lane.future = pool.submit(run, lane.store, client, lane.journal)


def main():
    root = Path(__file__).resolve().parents[3]
    private = root / '.local/optimization-codex-worker'
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    # No journal or claim is created while no real image executor is available.
    with ServiceLock(private / 'image-service.lock'):
        config = _private_source(private / 'environment.json')
        if config.get('ODOO_OPTIMIZATION_URL') != 'http://127.0.0.1:8069':
            raise ValueError('Unexpected service')
        client = Client(config['ODOO_OPTIMIZATION_URL'], config['ODOO_API_KEY'])
        retry_poll = UnknownRetryPoll(lambda: client.retry_unknown_tasks(('image.generate',)))
        os.environ.setdefault('OPTIMIZATION_CODEX_HOME', str(Path.home() / '.local/state/optimization-codex-host/auth'))
        os.environ.setdefault('OPTIMIZATION_CODEX_PROXY', 'http://127.0.0.1:7897')
        from .image_host import safe_run_one
        ready = ImageReadiness(probe_image_host)
        lanes = [ImageLane(private, i) for i in range(IMAGE_CONCURRENCY)]
        observer = start_styling(client, stop, ready)
        # Lease renewal continues during long generation calls and the shared capability probe.
        try:
            for i, lane in enumerate(lanes):
                lane.start(client, stop, ready, retry_poll if i == 0 else None)
            with ThreadPoolExecutor(max_workers=len(lanes), thread_name_prefix='image-host') as pool:
                while not stop.is_set():
                    if not observer.is_alive() or not all(lane.thread.is_alive() for lane in lanes):
                        raise RuntimeError('Image queue claimant stopped')
                    ready.tick()
                    if not stop.is_set():
                        pump_images(lanes, pool, ready, safe_run_one, client)
                    stop.wait(5)
        finally:
            stop.set()
            observer.join(timeout=35)
            for lane in lanes:
                if getattr(lane, 'thread', None) and lane.thread.is_alive():
                    lane.thread.join(timeout=35)



if __name__ == '__main__':
    os.umask(0o077)
    main()

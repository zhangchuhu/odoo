"""Independent leased queue for gallery reading, plan analysis and group checks."""
import base64
import hashlib
import json
import threading

from .client import APIError
from .styling_observer import check_gallery, observe_gallery, read_batch

_PATH = '/internal/meli-optimization/styling/'


class StylingNotAuthorized(PermissionError):
    """The server has not enabled this account for the optional styling queue."""


def _download(client, refs, lost):
    result = []
    for ref in refs:
        artifact_id = str(ref['id'])
        if lost.is_set() or not artifact_id.isascii() or not artifact_id.isdecimal() or int(artifact_id) < 1:
            raise ValueError('Invalid observation reference')
        artifact = client.artifact(artifact_id)
        raw = base64.b64decode(artifact['data'], validate=True)
        if (artifact['digest'] != ref['digest'] or hashlib.sha256(raw).hexdigest() != ref['digest']
                or str(artifact.get('artifact_id', artifact.get('id', artifact_id))) != artifact_id):
            raise ValueError('Stale observation reference')
        result.append(dict(id=artifact_id, digest=ref['digest'], raw=raw))
    return result


def run_one(client, *, reader=read_batch, heartbeat_seconds=45):
    try:
        claim = client.request('POST', _PATH + 'claim', {})
    except APIError as exc:
        if exc.status == 403:
            raise StylingNotAuthorized() from exc
        raise
    if not claim:
        return False
    lease = {key: claim[key] for key in ('kind', 'id', 'lease_token', 'lease_epoch')}
    done, lost = threading.Event(), threading.Event()

    def renew():
        while not done.wait(heartbeat_seconds):
            try:
                client.request('POST', _PATH + 'heartbeat', lease)
            except Exception:
                lost.set()
                return

    def guarded_reader(batch, prompt):
        if lost.is_set():
            raise ValueError('Lease unavailable')
        return reader(_download(client, batch, lost), prompt)

    heartbeat = threading.Thread(target=renew, name='styling-renew', daemon=True)
    heartbeat.start()
    try:
        kind = claim['kind']
        if kind not in ('analysis', 'evidence', 'checking'):
            raise ValueError('Unknown observation phase')
        targets = claim['targets']
        if kind == 'checking':
            result = check_gallery(targets, claim['look'], reader=guarded_reader)
        else:
            sources = claim['sources'] if kind == 'analysis' else []
            if kind == 'analysis' and not sources:
                raise ValueError('Missing merchandise references')
            result = observe_gallery(targets, sources, reader=guarded_reader)
    except Exception as exc:
        if not lost.is_set():
            client.request('POST', _PATH + 'fail', lease)
        print(json.dumps({'stage': 'styling_observation', 'kind': lease['kind'],
                          'exception_type': type(exc).__name__}), flush=True)
    else:
        # Lost completion responses are ambiguous. Never submit a failure after them.
        if not lost.is_set():
            try:
                client.request('POST', _PATH + 'complete', dict(lease, result=result))
            except (ValueError, APIError) as exc:
                # A rejected request cannot have committed. Lost replies remain ambiguous.
                if isinstance(exc, APIError) and exc.status not in (400, 409, 413, 422):
                    raise
                if not lost.is_set():
                    client.request('POST', _PATH + 'fail', lease)
    finally:
        done.set()
        heartbeat.join(timeout=16)
    return True


def start_styling(client, stop, ready):
    def loop():
        while not stop.is_set():
            try:
                active = ready.is_set() and run_one(client)
            except StylingNotAuthorized:
                # Existing image workers can continue to serve strict plans.
                print(json.dumps({'stage': 'styling_service', 'code': 'styling_role_required'}), flush=True)
                stop.wait()
                return
            except Exception as exc:
                print(json.dumps({'stage': 'styling_service', 'exception_type': type(exc).__name__}), flush=True)
                active = False
            stop.wait(1 if active else 10)

    thread = threading.Thread(target=loop, name='styling-observer', daemon=True)
    thread.start()
    return thread

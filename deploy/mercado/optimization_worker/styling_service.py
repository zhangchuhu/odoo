"""Independent leased queue for gallery reading, plan analysis and group checks."""
import base64
import hashlib
import json
import threading

from .client import APIError
from .styling_observer import ObservationFailure, check_gallery, observe_gallery

_PATH = '/internal/meli-optimization/styling/'


class StylingNotAuthorized(PermissionError):
    """The server has not enabled this account for the optional styling queue."""


def _validate_refs(refs):
    if not isinstance(refs, list) or not refs:
        raise ObservationFailure('inputs')
    seen = set()
    for ref in refs:
        if not isinstance(ref, dict):
            raise ObservationFailure('inputs')
        key, digest = str(ref.get('id')), ref.get('digest')
        if (not key.isascii() or not key.isdecimal() or key.startswith('0') or key in seen
                or not isinstance(digest, str) or len(digest) != 64
                or any(ch not in '0123456789abcdef' for ch in digest)):
            raise ObservationFailure('inputs')
        seen.add(key)


def _download(client, refs, lost):
    result = []
    for ref in refs:
        artifact_id = str(ref['id'])
        if lost.is_set():
            raise ValueError('Invalid observation reference')
        artifact = client.artifact(artifact_id)
        raw = base64.b64decode(artifact['data'], validate=True)
        if (artifact['digest'] != ref['digest'] or hashlib.sha256(raw).hexdigest() != ref['digest']
                or str(artifact.get('artifact_id', artifact.get('id', artifact_id))) != artifact_id):
            raise ValueError('Stale observation reference')
        result.append(dict(id=artifact_id, digest=ref['digest'], raw=raw))
    return result


def run_one(client, *, reader=None, heartbeat_seconds=45):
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

    def load(batch):
        try:
            images = _download(client, batch, lost)
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ObservationFailure('inputs') from None
        if lost.is_set():
            raise ObservationFailure('inputs')
        return images

    def report_progress(**fields):
        if lost.is_set():
            raise ObservationFailure('inputs')
        print(json.dumps(dict(stage='styling_observation', **fields)), flush=True)
        try:
            client.request('POST', _PATH + 'heartbeat', dict(lease, **fields))
        except APIError as exc:
            if not exc.transient:
                lost.set()
                raise ObservationFailure('inputs') from None
        except OSError:
            # Regular renewal still fences the worker during a progress outage.
            pass

    def fail(code):
        if not lost.is_set():
            print(json.dumps(dict(stage='styling_observation', diagnostic=code, exhausted=True)), flush=True)
            client.request('POST', _PATH + 'fail', dict(lease, diagnostic=code, exhausted=True))

    heartbeat = threading.Thread(target=renew, name='styling-renew', daemon=True)
    heartbeat.start()
    try:
        kind = claim['kind']
        if kind not in ('analysis', 'evidence', 'checking'):
            raise ValueError('Unknown observation phase')
        targets = claim['targets']
        _validate_refs(targets)
        options = dict(reader=reader, progress=report_progress, load=load)
        if kind == 'checking':
            result = check_gallery(targets, claim['look'], **options)
        else:
            sources = claim['sources'] if kind == 'analysis' else []
            if kind == 'analysis':
                _validate_refs(sources)
            result = observe_gallery(targets, sources, **options)
    except ObservationFailure as exc:
        fail(exc.diagnostic)
    except Exception:
        fail('inputs')
    else:
        # Lost completion responses are ambiguous. Never submit a failure after them.
        if not lost.is_set():
            try:
                client.request('POST', _PATH + 'complete', dict(lease, result=result))
            except (ValueError, APIError) as exc:
                # A rejected request cannot have committed. Lost replies remain ambiguous.
                if isinstance(exc, APIError) and exc.status not in (400, 409, 413, 422):
                    raise
                fail('checking_failed' if kind == 'checking' else 'observation_invalid')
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

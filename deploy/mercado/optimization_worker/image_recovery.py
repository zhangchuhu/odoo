"""Resume an interrupted image in its owning lane. No provider calls here."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import uuid

from .client import APIError
from .domain import canonical_hash
from .host_session import UnknownHostRequest, _capabilities, _check_usage, _raster, _verify_invocation


def _verify_file(store, path, digest):
    path = Path(path)
    if path.parent != store.files or path.is_symlink() or hashlib.sha256(_raster(path)[0]).hexdigest() != digest:
        raise ValueError('Invalid saved image')


def restore_output(store, r):
    """Prefer the exact invocation's saved bytes over retrying the generation."""
    attempts = r.get('quality_cycle', {}).get('attempts') or [{}]
    attempt = attempts[-1]
    retry = r.get('generation_retry', {})
    late = r.get('late_results', {}).get(attempt.get('attempt_id', 'legacy'))
    if not late and len(attempts) == 1 and r.get('late_result_path'):
        late = dict(path=r['late_result_path'], sha256=r['late_result_sha256'])
    if r.get('image_result_path'):
        _verify_invocation(r, r.get('image_result_invocation_id'))
        _verify_file(store, r['image_result_path'], r['image_result_digest'])
        key = 'candidate' if len(attempts) == 1 else 'candidate_%s' % attempt['number']
        upload = r.get('uploads', {}).get(key)
        if upload:
            if upload['sha256'] != r['image_result_digest']:
                raise ValueError('Staged upload differs from saved image')
            if not upload.get('artifact_id'):
                # Replay only the same image bytes, never the edit.
                r.setdefault('interrupted_uploads', {})[key] = r['uploads'].pop(key)
    elif late:
        _verify_file(store, late['path'], late['sha256'])
        _capabilities(r['capabilities'], 'image.generate')
        if retry:
            from .outfit_retry import settle
            r = settle(r)
        r.update(image_result_path=late['path'], image_result_digest=late['sha256'],
                 image_result_invocation_id=retry.get('invocation_id'))
    else:
        # No output for the current attempt. The normal unknown-result poll
        # requeues this task and supersedes only this external request.
        r.update(state='unknown', reason='host_interrupted')
        return r
    r.update(state='image_result_ready')
    return r


def interrupted_image(store, record):
    """An invalid receipt must not stop other slots or cause a second edit."""
    try:
        return restore_output(store, record)
    except (ValueError, OSError, TypeError, KeyError, IndexError):
        record.update(state='waiting', reason='image_checkpoint_invalid')
        return record


def _checkpoint(store, record):
    claim = record['claim']
    request = record['request_id']
    context = record['context']
    if (claim['task_type'] != 'image.generate' or claim['input_hash'] != canonical_hash(claim['payload'])
            or context['snapshot']['snapshot_id'] != claim['snapshot_id']):
        raise ValueError('Image input changed')
    try:
        host = store.inspect(request)
    except UnknownHostRequest:
        if record['phase'] in ('ready', 'calling'):
            return None, None  # Interrupted before enqueue.
        raise
    r = deepcopy(host)
    if (r['request_id'] != request or r['task_type'] != claim['task_type'] or r['payload'] != claim['payload']
            or r['binding'] != canonical_hash(dict(kind=claim['task_type'], payload=claim['payload'], context=context))
            or r['context'] != store.host_context(context)
            or r.get('resume_ack_pending')
            or (r.get('retired') and r.get('retirement_reason') != 'original_worker_lease_inactive')):
        raise ValueError('Original image checkpoint required')
    if r.get('quality_cycle'):
        _check_usage(r)
    if r['state'] in ('unknown', 'dispatched', 'upload_unknown', 'image_result_ready'):
        r = restore_output(store, r)
    elif r['state'] in ('qc_pending', 'best_qc_pending', 'comparison_pending'):
        uploads = [u for u in r['uploads'].values() if u.get('artifact_id') and u['path'] == r['candidate_path']]
        if not uploads:
            raise ValueError('Missing uploaded candidate')
        _verify_file(store, r['candidate_path'], uploads[0]['sha256'])
    elif r['state'] not in ('planning', 'inventory', 'prepared', 'resolved', 'skipped', 'terminal', 'waiting'):
        raise ValueError('Unsupported checkpoint')
    r.pop('retired', None)
    r.pop('retirement_reason', None)
    return host, r


def _resume(client, journal, store, record):
    claim, request = record['claim'], record['request_id']
    original, restored = _checkpoint(store, record)
    if not record.get('recovery_intent_id'):
        record['recovery_intent_id'] = uuid.uuid4().hex
        journal.save(record)
    proof = client.recover_lease(claim, request, record['recovery_intent_id'])
    if (not isinstance(proof, dict) or type(proof.get('lease_epoch')) is not int
            or proof['lease_epoch'] <= claim['lease_epoch'] or not proof.get('lease_token')
            or proof['lease_token'] == claim['lease_token']
            or any(proof.get(k) != claim[k] for k in ('id', 'task_type', 'company_id', 'snapshot_id', 'payload', 'input_hash'))):
        raise ValueError('Image recovery receipt mismatch')
    if restored:
        with store._db() as db:
            if store._get(db, request) != original:
                raise ValueError('Image changed during lease recovery')
            store._put(db, restored)
    pending = record.get('pending')
    if pending:
        # Odoo only rotates running tasks, so this wait never committed.
        # A late output now takes precedence over the obsolete retry request.
        if (pending['operation'] == 'wait' and pending['envelope']['body'].get('code') == 'image_result_unknown'
                and restored and restored['state'] == 'image_result_ready'):
            record.pop('pending')
            record['phase'] = 'host_pending'
        else:
            pending['envelope'].update(lease_epoch=proof['lease_epoch'], lease_token=proof['lease_token'])
    for name in ('done', 'outcome', 'lease_diagnostic', 'recovery_intent_id'):
        record.pop(name, None)
    journal.replace_claim(record, proof)


def resume_image(client, journal, store, diagnostic=None):
    """Called only with the worker journal and lane exclusively held."""
    for task_id in client.image_recovery_queue():
        if type(task_id) is not int or task_id <= 0:
            continue
        rows = journal.db.execute('SELECT record FROM runs WHERE id GLOB ?', (f'{task_id}:*',))
        records = [json.loads(data) for data, in rows]
        if not records:
            continue
        record = max(records, key=lambda r: r['claim']['lease_epoch'])
        if (record['claim']['id'] != task_id or not record.get('done') or record.get('outcome') != 'lease_lost'
                or record.get('phase') == 'prepare'):
            continue
        try:
            _resume(client, journal, store, record)
        except (APIError, OSError, KeyError, ValueError, TypeError) as exc:
            if diagnostic:
                diagnostic('recovery', 'image_recovery_blocked', record['claim'], exc)
            continue
        if diagnostic:
            diagnostic('recovery', 'image_recovered', record['claim'], None)
        return True
    return False

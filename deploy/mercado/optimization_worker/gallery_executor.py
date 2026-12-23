"""Serial, receipt-driven steps shared by the local scheduler and return socket."""
import tempfile
import time
from pathlib import Path

from .client import APIError, gallery_deadline
from .collector_progress import CollectorProgressError
from .direct_collection_mode import worker_manages_gallery, is_shein_quick_gallery
from .ranked_import import park, UNKNOWN


def owns_step(record, step):
    return (not record.get('retired') and is_shein_quick_gallery(record)
            and worker_manages_gallery(record)
            and (step['stage'] in ('image', 'reconcile_image', 'import', 'reconcile_import')
                 or (step['stage'] == 'finish' and record['collector_pending'].get('candidate_import_v1') is True)))


def local_gallery_work(record):
    if record.get('retired') or not is_shein_quick_gallery(record):
        return False
    from .research_return_bridge import next_gallery_step
    return bool(record['collector_pending'].get('gallery_failure_intent')
                or owns_step(record, next_gallery_step(record)))


def send_current_image(store, client, request, claim, step, ledger, renew, check_budget):
    from .candidate_image_upload import send
    from .gallery_download import fetch_gallery_original
    from .research_return_bridge import next_gallery_step
    from .visual_candidate import VisualCandidate

    record = store.inspect(request)
    if next_gallery_step(record) != step or step['stage'] != 'image':
        raise ValueError('Gallery image step changed')
    binding = record['collector_plan']
    identity = step['identity']
    raw = None
    if step['order'] == 0:
        review = VisualCandidate(ledger, (request, binding['digest'], claim['lease_epoch']),
                                 binding['plan'], None, claim)
        manifest = record['collector_pending']['gallery_manifests'][identity]
        raw = review.reuse_first_photo(store, identity, step['source'], manifest['variant'])
    if raw is None:
        raw = fetch_gallery_original(step['source'], binding['plan']['platform'], renew)
    with tempfile.TemporaryDirectory(prefix='direct-gallery-') as directory:
        path = Path(directory)/'original'
        path.write_bytes(raw)
        current = store.inspect(request)
        check_budget(current)
        if next_gallery_step(current) != step or current['collector_plan'] != binding:
            raise ValueError('Gallery changed during download')
        return send(store, request, claim, identity, path, None, client, renew,
                    source=step['source'], order=step['order'])


def _pause(store, request, record, identity, renew, reason=UNKNOWN):
    renew()
    with store._db() as db:
        if store._get(db, request) != record:
            raise ValueError('Gallery changed during reconciliation')
        park(record, reason, identity)
        store._put(db, record)
    return {'stage': 'paused'}


def advance_gallery_step(store, client, journal, request, *, deadline, claim, ledger, renew, check_budget):
    """Caller holds the host tick or its single serial socket. Stop at a product boundary."""
    from .research_return_bridge import next_gallery_step
    from .research_service import process_candidate_import_step, settle_interrupted_upload

    initial = store.inspect(request)
    step = next_gallery_step(initial)
    if not step or not owns_step(initial, step):
        raise ValueError('No Worker gallery step')
    identity = step.get('identity')
    checked_archive = False
    token = gallery_deadline.set(deadline)
    try:
        while True:
            record = store.inspect(request)
            if record.get('retired') or record['collector_plan'] != initial['collector_plan']:
                raise ValueError('Gallery claim changed')
            if record['state'] != 'candidate_images_pending':
                return {'stage': {'resolved':'complete', 'prepared':'prepared'}.get(record['state'], 'paused')}
            step = next_gallery_step(record)
            stage = step['stage']
            if not owns_step(record, step):
                return {'stage': stage}
            if (stage != 'finish' and step['identity'] != identity) or time.monotonic() >= deadline - 5:
                return {'stage': 'worker'}
            renew()
            if stage == 'reconcile_image':
                if not settle_interrupted_upload(store, client, journal, request):
                    return _pause(store, request, record, identity, renew)
            elif stage == 'image':
                check_budget(record)
                if not checked_archive and record['collector_pending'].get('ledger_v1') is True:
                    checked_archive = True
                    if process_candidate_import_step(store, client, journal, request):
                        continue
                try:
                    send_current_image(store, client, request, claim, step, ledger, renew, check_budget)
                except CollectorProgressError:
                    current = store.inspect(request)
                    if next_gallery_step(current) == step:
                        return _pause(store, request, current, identity, renew, 'page_unreadable')
                    raise
                except (APIError, OSError, ValueError) as exc:
                    # A lost response after saving the upload intent permits lookup only.
                    current = store.inspect(request)
                    after = next_gallery_step(current) or {}
                    if after == step and isinstance(exc, OSError) and not isinstance(exc, TimeoutError):
                        return _pause(store, request, current, identity, renew, 'page_unreadable')
                    if after.get('stage') != 'reconcile_image' or after.get('identity') != identity:
                        raise
            else:
                if stage in ('import','finish'):
                    check_budget(record)
                process_candidate_import_step(store, client, journal, request)
            current = store.inspect(request)
            if current['state'] == 'candidate_images_pending' and next_gallery_step(current) == step:
                if stage == 'reconcile_import' and current != record:
                    # Ranked import queries have their own bounded retry/parking policy.
                    return {'stage': 'worker'}
                return _pause(store, request, current, identity or '', renew)
    except ValueError:
        # require_gallery_budget already persisted the pause. Do not trip the service-wide gate.
        current = store.inspect(request)
        if current.get('state') == 'waiting' and current.get('reason') == 'ranked_budget_exhausted':
            return {'stage': 'paused'}
        raise
    finally:
        gallery_deadline.reset(token)

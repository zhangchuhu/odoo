"""Reconcile a completed Odoo gallery without creating image or import intents."""
import copy
import logging
import re

from .domain import canonical_hash


ARCHIVE_CONFLICT = {'state': 'conflict', 'reason': 'archive_unverified'}


def defer_archive_conflict(pending, identity):
    intent = pending.setdefault('candidate_imports', {}).setdefault(identity, {})
    if intent.get('state') != 'deferred':
        intent.update(state='deferred', reason='archive_unverified', attempts=intent.get('attempts', 0) + 1)


def recover_candidate(store, request, claim, identity, client, fence):
    lookup = getattr(client, 'recover_research_candidate', None)
    if not callable(lookup):
        return None
    record = store.inspect(request)
    pending = record.get('collector_pending') or {}
    if pending.get('candidate_import_v1') is not True or pending.get('ledger_v1') is not True:
        return None
    from .candidate_image_upload import _active
    from .research_return_bridge import next_gallery_step
    _active(record, claim, identity)
    prior = pending.get('candidate_imports', {}).get(identity, {})
    if prior.get('state') == 'deferred' and prior.get('reason') == 'archive_unverified':
        return ARCHIVE_CONFLICT
    if prior.get('state') == 'confirmed':
        return prior.get('receipt')
    step = next_gallery_step(record) or {}
    if step.get('identity') != identity or step['stage'] not in ('manifest', 'image', 'import', 'reconcile_import'):
        return None
    payload = record.get('context', {}).get('snapshot', {}).get('payload', {})
    card_only = payload.get('collection_mode') == 'card-only-v1'
    manifest = pending.get('gallery_manifests', {}).get(identity) or {}
    if card_only and not manifest.get('gallery_evidence'):
        # The current reviewed card must be bound to an observed variant before reusing any gallery.
        return None
    primary = record.get('primary_imports', {}).get(identity, {})
    variant = None
    if claim.get('shein_collection_policy') == 'primary-v1':
        if primary.get('state') != 'confirmed':
            return None
        variant = primary['evidence']['variant_key']
    # Recheck when a new import intent becomes uncertain, even after a previous miss.
    checkpoint = [claim['lease_epoch'], variant, prior.get('digest')]
    if pending.get('gallery_lookup_misses', {}).get(identity) == checkpoint:
        return None
    fence()
    saved = lookup(claim, request, identity, variant)
    if saved is not None and saved != ARCHIVE_CONFLICT:
        validate_recovery(saved, identity, primary if variant is not None else None)
        if card_only and saved['receipt'].get('gallery_evidence_sha256') != canonical_hash(manifest['gallery_evidence']):
            saved = ARCHIVE_CONFLICT
    fence()
    with store._db() as db:
        current = store._get(db, request)
        _, attempted_candidate = _active(current, claim, identity)
        now = current['collector_pending']
        recovered = now.get('gallery_recoveries', {}).get(identity)
        if recovered and saved == recovered['original']:
            return recovered['original']['receipt']
        if (next_gallery_step(current) != step or now.get('candidate_imports', {}).get(identity, {}) != prior
                or current.get('primary_imports', {}).get(identity, {}) != primary):
            # The native bridge can advance during the read-only Odoo lookup.
            # Retry from the newly committed step without acting on a stale one.
            from .client import APIError
            raise APIError()
        if saved == ARCHIVE_CONFLICT:
            if now['result'].get('ranking_manifest'):
                from .ranked_import import park, CONFLICT
                park(current,CONFLICT,identity)
            else:
                defer_archive_conflict(now, identity)
        elif saved is None:
            now.setdefault('gallery_lookup_misses', {})[identity] = checkpoint
        else:
            now.setdefault('gallery_recoveries', {})[identity] = dict(
                original=saved, attempt=prior, attempted_candidate=attempted_candidate,
                attempted_manifest=now.get('gallery_manifests', {}).get(identity), keep_current_card=card_only)
            receipt = saved['receipt']
            now.setdefault('candidate_imports', {})[identity] = dict(
                state='confirmed', receipt=receipt, library_id=receipt['library_id'], digest=receipt['payload_hash'])
        store._put(db, current)
    if saved == ARCHIVE_CONFLICT:
        logging.getLogger(__name__).warning('Gallery archive unverified task=%s identity=%s action=defer', claim.get('id'), identity)
        return ARCHIVE_CONFLICT
    if saved:
        logging.getLogger(__name__).info(
            'Gallery recovery task=%s epoch=%s identity=%s operation=candidate-import/recovery '
            'library=%s original_request=%s action=advance',
            claim.get('id'), claim.get('lease_epoch'), identity, saved['receipt']['library_id'], saved['source_request_id'])
    return saved['receipt'] if saved is not None else None


def validate_recovery(saved, identity, primary=None):
    candidate, receipt = saved['candidate'], saved['receipt']
    images = candidate['images']
    if (candidate['platform'] + ':' + candidate['item_id'] != identity or receipt['identity'] != identity
            or not saved.get('source_request_id') or type(receipt.get('library_id')) is not int or receipt['library_id'] < 1
            or not re.fullmatch('[0-9a-f]{64}', receipt.get('payload_hash', ''))
            or not isinstance(saved.get('evidence'), list) or not saved['evidence']
            or not images or [i['source'] for i in images] != candidate.get('gallery_image_urls', [candidate.get('image_url')])
            or [i['order'] for i in images] != list(range(len(images)))
            or any(not re.fullmatch('[1-9][0-9]*', str(i.get('artifact_id'))) or
                   not re.fullmatch('[0-9a-f]{64}', i.get('sha256', '')) for i in images)):
        raise ValueError('Invalid recovered gallery receipt')
    if primary and (receipt.get('gallery_state') != 'complete' or receipt['variant_key'] != primary['evidence']['variant_key']
                    or receipt['library_id'] != primary['receipt']['library_id']
                    or images[0]['source'] != primary['receipt']['primary_source']
                    or images[0]['sha256'] != primary['receipt']['primary_sha256']):
        raise ValueError('Recovered gallery differs from the archived primary')


def apply_recoveries(result, pending):
    from .research_result_candidates import all_candidates
    evidence = {item['id']: item for item in result['evidence']}
    for row in all_candidates(result):
        identity = row['platform'] + ':' + row['item_id']
        recovery = pending.get('gallery_recoveries', {}).get(identity)
        if not recovery:
            continue
        saved = recovery['original']
        original = copy.deepcopy(saved['candidate'])
        original.setdefault('gallery_image_urls', [image['source'] for image in original['images']])
        mapping = {}
        for proof in saved['evidence']:
            key = proof['id']
            if key in evidence and evidence[key] != proof:
                key = 'archive-' + canonical_hash(proof)[:32]
            mapped = dict(proof, id=key)
            if key not in evidence:
                result['evidence'].append(mapped)
                evidence[key] = mapped
            elif evidence[key] != mapped:
                raise ValueError('Archived evidence identifier conflict')
            mapping[proof['id']] = key
        for item in [original, *original['images']]:
            item['evidence_ids'] = [mapping[key] for key in item['evidence_ids']]
        if recovery.get('keep_current_card') or original.get('sales_tier') != row.get('sales_tier'):
            # The current collection's observations determine membership in its result tier.
            # Only the gallery and its image evidence come from the prior import.
            row.update(images=original['images'], gallery_image_urls=original['gallery_image_urls'])
            continue
        archived_state = {key: row[key] for key in ('gallery_state', 'library_id') if key in row}
        row.clear()
        row.update(original, **archived_state)

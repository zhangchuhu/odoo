"""Scope and durable handoff of completed SHEIN homepage rounds."""
import os

from .direct_collection_mode import uses_continuous_search
from .domain import canonical_hash
from .shein_four_groups import eligible, verify_binding


def auto_round_scope() -> str:
    return 'v5' if os.environ.get('SHEIN_AUTO_ROUND_SUBMIT') == 'v5' else 'off'


def eligible_round(record: dict, claim: dict, *, scoped: bool) -> bool:
    if record.get('auto_round_version') != 1:
        return False
    snapshot = record['context']['snapshot']
    binding = record['collector_plan']
    signed = dict(binding)
    digest = signed.pop('digest', None)
    if (record.get('retired') or record.get('task_type') != 'research.bestseller'
            or record['payload'] != claim['payload'] or not eligible(snapshot['payload'])
            or not uses_continuous_search(record) or digest != canonical_hash(signed)
            or binding['request_id'] != record['request_id']
            or binding['case_id'] != snapshot['case_id']
            or any(binding[k] != claim[k] for k in ('input_hash', 'company_id', 'snapshot_id'))
            or binding['plan']['strategy'] != 'shein-home-v1'
            or record['suggestion_selection']['search_term_version'] != 5):
        raise ValueError('Invalid automatic round scope')
    verify_binding(record, claim)
    return scoped is True and auto_round_scope() == 'v5'


def round_key(record, claim, index):
    binding = record['collector_plan']
    if type(index) is not int or not 0 <= index < len(binding['plan']['queries']):
        raise ValueError('Invalid round index')
    return [record['request_id'], binding['digest'], claim['lease_epoch'], index]


def reserve_round(store, request_id: str, claim: dict, step: dict, observed_at: str) -> dict:
    """Record the first observation. The upload intent is claimed by import_evidence."""
    index = step['query_index']
    with store._db() as db:
        record = store._get(db, request_id)
        if (record['state'] != 'prepared' or step['stage'] != 'round_end'
                or not eligible_round(record, claim, scoped=True)):
            raise ValueError('Inactive round')
        previous = (record.get('completed_homepage_gallery') or {}).get('homepage_round')
        if previous and index <= previous['index']:
            raise ValueError('Round already completed')
        key = round_key(record, claim, index)
        reservation = record.get('auto_round')
        if reservation:
            if reservation['key'] == key:
                return reservation
            if not previous or previous['index'] != reservation['key'][-1]:
                raise ValueError('Previous round unresolved')
        record['auto_round'] = dict(key=key, observed_at=observed_at)
        store._put(db, record)
        return record['auto_round']


def classify_round(record: dict, index: int) -> str:
    if record.get('retired'):
        raise ValueError('Retired request')
    state = record['state']
    if state == 'resolved' and record.get('result'):
        return 'complete'
    if state == 'prepared':
        previous = (record.get('completed_homepage_gallery') or {}).get('homepage_round') or {}
        if previous.get('index') == index and previous.get('final') is False:
            return 'continue'
    pending = record.get('collector_pending') or {}
    if (pending.get('homepage_round') or {}).get('index') == index:
        if state == 'collector_upload_unknown':
            return 'reconcile'
        if state == 'candidate_images_pending' and pending.get('artifact_id'):
            return 'gallery'
    return 'blocked'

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

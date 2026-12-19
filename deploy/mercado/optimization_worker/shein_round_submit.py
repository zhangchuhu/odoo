"""Scope and durable handoff of completed SHEIN homepage rounds."""
import os

from .direct_collection_mode import uses_continuous_search
from .domain import canonical_hash
from .shein_four_groups import eligible, verify_binding


class HomepageExpired(ValueError):
    pass


def auto_round_scope() -> str:
    return 'v5' if os.environ.get('SHEIN_AUTO_ROUND_SUBMIT') == 'v5' else 'off'


def eligible_round(record: dict, claim: dict, *, scoped: bool) -> bool:
    if record.get('auto_round_version') != 1:
        return False
    snapshot = record['context']['snapshot']
    binding = record['collector_plan']
    signed = dict(binding)
    digest = signed.pop('digest', None)
    policy = binding.get('ranked_policy') or {}
    mx = policy.get('platform') == 'mercado-libre-mx'
    if (record.get('retired') or record.get('task_type') != 'research.bestseller'
            or record['payload'] != claim['payload'] or (not mx and not eligible(snapshot['payload']))
            or not uses_continuous_search(record) or digest != canonical_hash(signed)
            or binding['request_id'] != record['request_id']
            or binding['case_id'] != snapshot['case_id']
            or any(binding[k] != claim[k] for k in ('input_hash', 'company_id', 'snapshot_id'))
            or (not mx and (binding['plan']['strategy'] != 'shein-home-v1'
                            or record['suggestion_selection']['search_term_version'] != 5))):
        raise ValueError('Invalid automatic round scope')
    if mx:
        from .mercado_homepage import verify_round
        verify_round(record,claim,dict(query_index=0))
        return scoped is True
    verify_binding(record, claim)
    return scoped is True and auto_round_scope() == 'v5'


def round_key(record, claim, index):
    binding = record['collector_plan']
    if binding.get('ranked_policy',{}).get('platform') == 'mercado-libre-mx':
        from .mercado_homepage import verify_round
        verify_round(record,claim,dict(query_index=index))
    elif type(index) is not int or not 0 <= index < len(binding['plan']['queries']):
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
                if reservation['observed_at'] != observed_at:
                    raise ValueError('Observation changed')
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


def stamp_ready(db, scope, config, step):
    """Persist the first observation in the same transaction as the final step."""
    if not config.get('auto_round') or step['stage'] != 'round_end':
        return
    from datetime import datetime, timezone
    db.execute("""CREATE TABLE IF NOT EXISTS shein_round_ready (
        request_id TEXT, plan_digest TEXT, lease_epoch INTEGER, query_index INTEGER,
        observed_at TEXT NOT NULL, PRIMARY KEY(request_id,plan_digest,lease_epoch,query_index))""")
    db.execute('INSERT OR IGNORE INTO shein_round_ready VALUES (?,?,?,?,?)',
               (*scope, step['query_index'], datetime.now(timezone.utc).isoformat()))


def observation(path, record, claim, step):
    from contextlib import closing
    from datetime import datetime, timedelta, timezone
    import sqlite3
    key = round_key(record, claim, step['query_index'])
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        row = db.execute('''SELECT observed_at FROM shein_round_ready
            WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND query_index=?''', key).fetchone()
        policy = record['collector_plan'].get('ranked_policy')
        scopes = [tuple(key[:3])]
        if policy and policy['sorts'] != ['default']:
            from .ranked_rounds import child
            scopes = [child(tuple(key[:3]), code) for code in policy['sorts']]
        # The last verdict can predate a restart even if round_end is
        # returned for the first time now. Check the actual page timestamps.
        now = datetime.now(timezone.utc)
        from .domain import homepage_selection as hp
        reads = [datetime.fromisoformat(raw) for scope in scopes for raw, index in db.execute(
            '''SELECT observed_at,query_index FROM shein_direct_search_reads_v1
               WHERE request_id=? AND plan_digest=? AND lease_epoch=?''', scope)
                 if not hp.enabled(policy) or index==key[3] or (hp.global_pool.active(policy) and index < key[3])]
        if hp.enabled(policy) and any(at.utcoffset()==timedelta(0) and at<=now-timedelta(hours=24) for at in reads):
            raise HomepageExpired('Expired homepage observations')
        if not reads or any(at.utcoffset() != timedelta(0) or not now-timedelta(hours=24) < at <= now for at in reads):
            raise ValueError('Stale search observation')
        if policy:
            from .ranked_pool import state
            saved = state(db, tuple(key[:3]))
            if not saved.get('frozen') or saved['policy'] != policy or saved['term'] != key[3]:
                raise ValueError('Ranking not frozen')
            if policy.get('platform') == 'mercado-libre-mx':
                page = db.execute('''SELECT status FROM card_v3_pages
                    WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND query_index=? AND page=1''', key).fetchone()
                if page != ('home_complete',) or not saved.get('rounds') or saved['rounds'][-1]['index'] != key[3]:
                    raise ValueError('Incomplete Mercado page')
        else:
            current, = db.execute('''SELECT max(query_index) FROM shein_search_rounds
                WHERE request_id=? AND plan_digest=? AND lease_epoch=?''', key[:3]).fetchone()
            if current != key[3]:
                raise ValueError('Stale round')
            if step.get('receipt'):
                receipt = step['receipt']
                if receipt.get('terminal') is not True or not db.execute('''SELECT 1 FROM shein_term_runs
                    WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND query_index=? AND term_id=?''',
                    (*key, receipt['term_id'])).fetchone():
                    raise ValueError('Unexpected round receipt')
    if not row:
        raise ValueError('Missing round observation')
    now = datetime.now(timezone.utc)
    stamp = datetime.fromisoformat(row[0])
    if stamp.utcoffset() != timedelta(0) or not now - timedelta(hours=24) <= stamp <= now:
        raise ValueError('Invalid original observation')
    return row[0]


def check_intent(record, claim, homepage_round, reservation, observed_at):
    if not record.get('auto_round_version') and reservation is None:
        return
    if (not reservation or not homepage_round or reservation != record.get('auto_round')
            or reservation['key'] != round_key(record, claim, homepage_round['index'])
            or reservation['observed_at'] != observed_at
            or not eligible_round(record, claim, scoped=True)):
        raise ValueError('Worker round reservation required')

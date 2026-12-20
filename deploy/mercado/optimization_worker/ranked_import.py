"""A reserved delivery may have committed. Never resend on an ambiguous lookup."""
import logging
import sqlite3
import time
from contextlib import closing

from .client import APIError
from .domain import canonical_hash

CONFLICT = 'ranked_import_conflict'
UNKNOWN = 'ranked_receipt_unknown'
BUDGET = 'ranked_budget_exhausted'


def import_decision(intent, lookup, *, budget_ok):
    if lookup == 'confirmed':
        return 'confirm'
    if lookup == 'conflict' or intent.get('reason') == 'rank_order_conflict':
        return 'pause'
    if intent.get('attempts') == 0 and lookup == 'absent':
        return 'post' if budget_ok else 'pause'
    # Never treat a null response as proof of rollback. A second attempt needs
    # explicit evidence of rejection and a fresh legal-slot check.
    if (lookup == 'rejected' and intent.get('reason') == 'gallery_conflict'
            and intent.get('attempts') == 1 and budget_ok
            and time.time() >= intent.get('sent_at',float('inf')) + 30):
        return 'post'
    if intent.get('queries',0) >= 2 or lookup == 'absent' and intent.get('reason') == 'gallery_conflict':
        return 'pause'
    return 'reconcile'


def exhausted(store, record, claim, fence):
    from .ranked_gallery import heartbeat
    plan = record.get('collector_plan') or {}
    if not plan.get('ranked_policy'):
        return False
    key = record['request_id'], plan['digest'], claim['lease_epoch']
    fence()
    path = store.path.parent / 'collector-bindings.sqlite'
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=rw', uri=True)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        paused = heartbeat(db, key, record.get('ranked_resume'), time.time(), fence=lambda:True)
        if paused:
            heartbeat(db, key, None, time.time(), fence=lambda:True, waiting=True)
        return paused


def park(record, reason, identity):
    record.update(state='waiting',reason=reason,resume_state=record['state'],ranked_wait_identity=identity)
    logging.getLogger(__name__).warning('Ranked gallery paused reason=%s identity=%s',reason,identity)


def deliver(store, request, claim, identity, client, fence, payload, digest, budget_ok):
    def update(expected, **values):
        with store._db() as db:
            record = store._get(db,request)
            intent = record['collector_pending']['candidate_imports'][identity]
            if (record.get('retired') or record['state']!='candidate_images_pending'
                    or intent != expected or intent['digest'] != digest):
                return None
            reason = values.pop('pause',None)
            if reason:
                park(record,reason,identity)
            intent.update(values)
            store._put(db,record)
            return intent

    record = store.inspect(request)
    intent = record['collector_pending']['candidate_imports'][identity]
    if intent['state'] != 'unknown':
        return intent.get('receipt')
    result = None
    if intent.get('attempts') == 0:
        fence()
        if not (budget_ok() if budget_ok else not exhausted(store,record,claim,fence)):
            update(intent,pause=BUDGET)
            return None
        intent = update(intent,attempts=1,sent_at=time.time(),reason='receipt_unknown')
        if intent is None:
            return None
        try:
            result = client.import_research_candidate(claim,request,payload)
        except (APIError,OSError) as exc:
            if isinstance(exc,APIError) and exc.status == 409:
                intent = update(intent,reason=exc.code or 'gallery_conflict')
                if intent is None:
                    return None
    if result is None and intent.get('queries',0)<2:
        intent = update(intent,queries=intent.get('queries',0)+1)
        if intent is None:
            return None
        try:
            fence()
            result = client.research_candidate_import_status(claim,request,identity)
        except (APIError,OSError):
            result = None
    if result is not None:
        valid = (isinstance(result,dict) and result.get('identity')==identity and result.get('payload_hash')==digest
                 and type(result.get('library_id')) is int and result['library_id']>0
                 and (result.get('gallery_evidence_sha256')==canonical_hash(payload['gallery_evidence'])
                      if 'gallery_evidence' in payload else type(result.get('screenshot_artifact_id')) is int
                      and result['screenshot_artifact_id']>0))
        if valid:
            fence()
            if update(intent,state='confirmed',receipt=result,library_id=result['library_id'],reason=None):
                return result
        else:
            update(intent,pause=CONFLICT)
    elif import_decision(intent,'absent',budget_ok=False)=='pause':
        update(intent,pause=CONFLICT if intent.get('reason') in ('gallery_conflict','rank_order_conflict') else UNKNOWN)
    return None

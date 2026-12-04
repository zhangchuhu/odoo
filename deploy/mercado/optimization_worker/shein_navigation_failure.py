"""Bound task-tab navigation failure receipts, scoped to one authenticated queue."""
from datetime import datetime,timezone
import json
import re


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS shein_navigation_failures(
        request_id TEXT,plan_digest TEXT,lease_epoch INTEGER,attempt_id TEXT,product_id TEXT,body TEXT,
        PRIMARY KEY(request_id,plan_digest,lease_epoch,attempt_id))''')


WHERE=' WHERE request_id=? AND plan_digest=? AND lease_epoch=?'


def release_skipped_photos(db, scope, ordinal, failure):
    # Account for verified temporary photos before freeing the skipped candidate's slots.
    params = (scope, ordinal)
    failure['released_photos'] = db.execute(
        'SELECT count(*) FROM visual_photos WHERE scope=? AND ordinal=? AND sha IS NOT NULL', params
    ).fetchone()[0]
    db.execute('DELETE FROM visual_photos WHERE scope=? AND ordinal=?', params)


def record(db,key,event,queue,details,eligible,visual_done,config,visual_scope):
    from .shein_home_sales import parse_sales
    initialize(db)
    attempt=event['attempt_id']
    elapsed=event['duration_ms']
    if (not isinstance(attempt,str) or not re.fullmatch('[a-f0-9-]{36}',attempt) or
            type(elapsed) is not int or not 0<=elapsed<=120000 or event['code'] not in ('tab_mismatch','content_unavailable')):
        raise ValueError('Invalid candidate navigation receipt')
    old=db.execute('SELECT body FROM shein_navigation_failures'+WHERE+' AND attempt_id=?',(*key,attempt)).fetchone()
    if old:
        prior=json.loads(old[0])
        if any(prior[k]!=event[k] for k in ('stage','identity','code','duration_ms')):
            raise ValueError('Navigation receipt changed')
        return prior['decision']
    if visual_done<len(eligible):
        pid=eligible[visual_done]['identity']
        index=next(i for i,row in enumerate(details) if row['identity']==pid)
        stage='visual'
    elif len(details)<len(queue) and len(eligible)<config.get('visual_limit',30):
        index=len(details)
        pid=queue[index][0]
        stage='detail'
    else:
        raise ValueError('No current candidate')
    if event['identity']!=config.get('platform','shein-us')+':'+pid or event['stage']!=stage:
        raise ValueError('Navigation candidate changed')
    previous=details[index-1].get('visual_failures',[]) if index else []
    pending=[json.loads(raw) for raw, in db.execute('SELECT body FROM shein_navigation_failures'+WHERE+' AND product_id=? ORDER BY rowid',(*key,pid))]
    row=details[index] if stage=='visual' else None
    history=list(row.get('visual_failures',[])) if row else pending
    systemic=event['code']=='tab_mismatch' and any(f['code']=='tab_mismatch' for f in previous)
    decision='wait' if systemic else 'skipped' if history or config.get('card_only') else 'retry'
    failure=dict(attempt_id=attempt,identity=event['identity'],stage=stage,code=event['code'],duration_ms=elapsed,
                 timestamp=datetime.now(timezone.utc).isoformat(),decision=decision)
    db.execute('INSERT INTO shein_navigation_failures VALUES (?,?,?,?,?,?)',(*key,attempt,pid,json.dumps(failure)))
    if decision=='wait':
        return decision
    if row:
        row.setdefault('visual_failures',[]).append(failure)
        if decision=='skipped':
            row['status']='exclude'
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='visual_photos'").fetchone():
                release_skipped_photos(db, visual_scope, visual_done, failure)
        db.execute('UPDATE card_v3_details SET body=?'+WHERE+' AND ordinal=?',(json.dumps(row),*key,index))
    elif decision=='skipped':
        card=queue[index][1]
        row=dict(identity=pid,status='exclude',review_decision='detail_unavailable',min_reviews=config['min_reviews'],
                 sales_text=card['sales_text'],sales_lower_bound=parse_sales(card['sales_text']),visual_failures=history+[failure])
        db.execute('INSERT INTO card_v3_details VALUES (?,?,?,?,?,?)',(*key,index,pid,json.dumps(row)))
    return decision


def inherit(db,key,index,pid):
    initialize(db)
    histories=[json.loads(raw) for raw, in db.execute('SELECT body FROM shein_navigation_failures'+WHERE+
                                                      ' AND product_id=? ORDER BY rowid',(*key,pid))]
    retries=[item for item in histories if item['stage']=='detail' and item['decision']=='retry']
    if retries:
        row=json.loads(db.execute('SELECT body FROM card_v3_details'+WHERE+' AND ordinal=?',(*key,index)).fetchone()[0])
        row['visual_failures']=retries
        db.execute('UPDATE card_v3_details SET body=?'+WHERE+' AND ordinal=?',(json.dumps(row),*key,index))

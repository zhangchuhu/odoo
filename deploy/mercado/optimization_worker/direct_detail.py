"""Advance one explicitly enabled SHEIN detail pilot in its frozen search ledger."""
import hashlib
import json
from uuid import NAMESPACE_URL, UUID, uuid5

from .card_sales_v3_pipeline import record_shein_detail, visual_budget
from .collector_import import _identity, valid_detail_fields
from .collector_progress import record_shein_confirmation
from .shein_home_sales import classify_candidate
from .shein_navigation_failure import record as record_failure

WHERE = ' WHERE request_id=? AND plan_digest=? AND lease_epoch=?'


def operation_id(scope, index, pid):
    return hashlib.sha256(json.dumps([*scope, index, pid]).encode()).hexdigest()


def queue_state(db, scope, config):
    queue = [(pid, json.loads(body)) for pid, body in db.execute(
        'SELECT product_id, body FROM card_v3_queue' + WHERE + ' ORDER BY ordinal', scope)]
    details = [json.loads(body) for body, in db.execute(
        'SELECT body FROM card_v3_details' + WHERE + ' ORDER BY ordinal', scope)]
    eligible = [row for row in details if row['status'] != 'exclude']
    done, = db.execute('SELECT count(*) FROM card_v3_visual_evidence' + WHERE, scope).fetchone()
    if not db.execute('SELECT 1 FROM card_v3_meta' + WHERE, scope).fetchone():
        step = dict(stage='search')
    elif done < len(eligible):
        pending = None
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='shein_term_runs'").fetchone():
            pending = db.execute("SELECT term_id,confirmed FROM shein_term_runs" + WHERE +
                                 " AND reason='pending_recovery'", scope).fetchone()
        if pending:
            step = dict(stage='awaiting_term', term_id=pending[0], confirmed=pending[1])
        else:
            step = dict(stage='visual', product_id=eligible[done]['identity'])
    elif len(details) >= len(queue) or len(eligible) >= visual_budget(db, scope, {}, config):
        step = dict(stage='finished')
    else:
        pid, card = queue[len(details)]
        step = dict(stage='detail', product_id=pid, url=card['url'].split('#')[0] + '#codex-detail=' + pid,
                    operation_id=operation_id(scope, len(details), pid))
        attempts, = db.execute('SELECT count(*) FROM direct_detail_reads WHERE operation_id=?',
                               (step['operation_id'],)).fetchone()
        step['navigation_attempt_id'] = str(uuid5(NAMESPACE_URL, f"{step['operation_id']}:{attempts}"))
    return step, queue, details, eligible, done


def process(db, scope, config, data, fence):
    with db:
        db.execute('BEGIN IMMEDIATE')
        if fence() is not True:
            raise ValueError('Inactive lease')
        db.execute('''CREATE TABLE IF NOT EXISTS direct_detail_scopes(
            request_id TEXT, plan_digest TEXT, lease_epoch INTEGER,
            PRIMARY KEY(request_id,plan_digest,lease_epoch))''')
        db.execute('INSERT OR IGNORE INTO direct_detail_scopes VALUES (?,?,?)',scope)
        db.execute('''CREATE TABLE IF NOT EXISTS direct_detail_reads(
            operation_id TEXT, read_id TEXT, payload TEXT NOT NULL, result TEXT NOT NULL,
            PRIMARY KEY(operation_id, read_id))''')
        step, queue, details, eligible, done = queue_state(db, scope, config)
        if data is None:
            return step
        obs = data['observation']
        op = data['operation_id']
        if not isinstance(obs, dict) or not isinstance(obs.get('read_id'), str) or not isinstance(op, str):
            raise ValueError('Invalid read envelope')
        read_id = str(UUID(obs['read_id']))
        body = json.dumps(obs, sort_keys=True, allow_nan=False)
        if len(body) > 8192:
            raise ValueError('Oversize observation')
        prior = db.execute('SELECT payload,result FROM direct_detail_reads WHERE operation_id=? AND read_id=?',
                           (op, read_id)).fetchone()
        if prior:
            if body != prior[0] or not any(operation_id(scope,i,pid)==op for i,(pid,_) in enumerate(queue)):
                raise ValueError('Conflicting receipt')
            return dict(step, saved=prior[1])
        if step.get('operation_id') != op or step['stage'] != 'detail':
            raise ValueError('Stale candidate')
        pid, card = queue[len(details)]
        status = obs['status']
        if status in ('product_unavailable','product_redirect'):
            if read_id != step['navigation_attempt_id'] or set(obs) != {'read_id','status'}:
                raise ValueError('Expected the current navigation attempt')
        if status == 'blocked':
            return dict(step, action='wait')
        missing = False
        if status == 'ok':
            if set(obs) != {'status','read_id','product_id','detail_url','title','reviews_display',
                            'rating_display','price_observation','listed_at'}:
                raise ValueError('Unexpected observation fields')
            if any(value is not None and (not isinstance(value, str) or len(value)>100)
                   for value in (obs['reviews_display'],obs['rating_display'])):
                raise ValueError('Invalid metric')
            if (obs.get('product_id') != pid or _identity(obs['detail_url'],'shein-us')[0] != pid
                    or not isinstance(obs['title'],str) or not 0 < len(obs['title'].strip()) <= 2000):
                raise ValueError('Unexpected product')
            detail = dict(identity='shein-us:'+pid, status='rejected', reason='metric_missing_or_ambiguous',
                          product_id=pid, detail_url=obs['detail_url'], title=obs['title'], category=None,
                          visual_category_code=None, sold_display=None, reviews_display=obs['reviews_display'],
                          rating_display=obs['rating_display'], match_level=None, visual_features=None,
                          price_observation=obs['price_observation'], listed_at=obs['listed_at'])
            if not valid_detail_fields(detail,shein_home=True):
                raise ValueError('Invalid product observation')
            decision = classify_candidate(card, detail, min_sold=config['min_sold'],
                                          min_reviews=config['min_reviews'], min_rating=config['min_rating'])
            missing = decision in ('rating_missing', 'review_missing')
            if decision == 'identity_mismatch':
                status = decision
        if missing or status in ('not_ready','read_failed','identity_mismatch','product_unavailable','product_redirect'):
            event = dict(attempt_id=read_id, duration_ms=0, code='tab_mismatch' if status in ('identity_mismatch','product_redirect')
                         else 'content_unavailable', stage='detail', identity='shein-us:'+pid)
            result = record_failure(db,scope,event,queue,details,eligible,done,config,None)
        elif status == 'ok':
            result = record_shein_detail(db,scope,len(details),detail,config['min_sold'],config['min_reviews'],
                                         fence=fence,min_rating=config['min_rating'],metric_source='product_detail',
                                         visual_limit=config['visual_limit'])
            db.execute('INSERT INTO card_v3_detail_observations VALUES (?,?,?,?,?)',
                       (*scope,len(details),json.dumps(detail,ensure_ascii=False)))
            record_shein_confirmation(db,scope,'detail',pid)
        else:
            raise ValueError('Unknown observation status')
        db.execute('INSERT INTO direct_detail_reads VALUES (?,?,?,?)',(op,read_id,body,result))
        if fence() is not True:
            raise ValueError('Inactive lease')
        return dict(queue_state(db,scope,config)[0],saved=result)

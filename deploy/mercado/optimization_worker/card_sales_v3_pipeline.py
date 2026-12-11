"""Durable selection pipeline; caller authenticates the page and image evidence."""
import json
from .card_sales_v3 import merge_candidates, parse_sales, classify_detail, rank_visual
from .card_sales_v3_checkpoints import known_count,query_candidates


def initialize_pipeline(db):
    db.execute('''CREATE TABLE IF NOT EXISTS card_v3_queue (request_id TEXT,plan_digest TEXT,lease_epoch INTEGER,
      ordinal INTEGER,product_id TEXT,body TEXT,PRIMARY KEY(request_id,plan_digest,lease_epoch,ordinal))''')
    db.execute('''CREATE TABLE IF NOT EXISTS card_v3_details (request_id TEXT,plan_digest TEXT,lease_epoch INTEGER,
      ordinal INTEGER,product_id TEXT,body TEXT,PRIMARY KEY(request_id,plan_digest,lease_epoch,ordinal))''')
    db.execute('''CREATE TABLE IF NOT EXISTS card_v3_detail_observations (request_id TEXT,plan_digest TEXT,lease_epoch INTEGER,
      ordinal INTEGER,body TEXT NOT NULL,PRIMARY KEY(request_id,plan_digest,lease_epoch,ordinal))''')
    db.execute('''CREATE TABLE IF NOT EXISTS card_v3_visual (request_id TEXT,plan_digest TEXT,lease_epoch INTEGER,
      ordinal INTEGER,product_id TEXT,body TEXT,PRIMARY KEY(request_id,plan_digest,lease_epoch,ordinal))''')
    db.execute('''CREATE TABLE IF NOT EXISTS card_v3_meta (request_id TEXT,plan_digest TEXT,lease_epoch INTEGER,
      threshold INTEGER,PRIMARY KEY(request_id,plan_digest,lease_epoch))''')
    db.execute('''CREATE TABLE IF NOT EXISTS card_v3_visual_source (request_id TEXT,plan_digest TEXT,lease_epoch INTEGER,
      body TEXT NOT NULL,PRIMARY KEY(request_id,plan_digest,lease_epoch))''')
    db.execute('''CREATE TABLE IF NOT EXISTS card_v3_visual_evidence (request_id TEXT,plan_digest TEXT,lease_epoch INTEGER,
      ordinal INTEGER,body TEXT NOT NULL,PRIMARY KEY(request_id,plan_digest,lease_epoch,ordinal))''')


def _fence(fence):
    if not callable(fence) or fence() is not True:raise ValueError('Active lease required')


def _body(value):return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False)


def freeze_queue(db,scope,*,plan_exhausted,fence,homepage_only=False,platform='mercado-libre-mx',threshold=None,sales_known_target=100):
    _fence(fence)
    if type(plan_exhausted) is not bool or type(homepage_only) is not bool:raise ValueError('Plan status required')
    if platform not in ('mercado-libre-mx','shein-us') or (platform=='shein-us' and (not homepage_only or type(threshold) is not int or threshold<0)):
        raise ValueError('Invalid platform or task threshold')
    existing=db.execute('SELECT product_id FROM card_v3_queue WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY ordinal',scope).fetchall()
    frozen=db.execute('SELECT 1 FROM card_v3_meta WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope).fetchone()
    if frozen:return [row[0] for row in existing]
    queries=db.execute('SELECT query_index,query FROM card_v3_queries WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY query_index',scope).fetchall()
    if len(queries)<3 or len(queries)>9 or [x[0] for x in queries]!=list(range(len(queries))):raise ValueError('Invalid search plan')
    if platform=='shein-us':
        from .home_collection_policy import shein_home_query_candidates,shein_known_count
        known=shein_known_count(db,scope)
        if known>=sales_known_target:
            missing=db.execute("""SELECT 1 FROM card_v3_batches b LEFT JOIN card_v3_batch_evidence e
                USING(request_id,plan_digest,lease_epoch,query_index,page,batch_index)
                WHERE b.request_id=? AND b.plan_digest=? AND b.lease_epoch=? AND
                (b.page<>1 OR e.batch_index IS NULL) AND NOT EXISTS
                (SELECT 1 FROM card_v3_pages p WHERE p.request_id=b.request_id AND
                 p.plan_digest=b.plan_digest AND p.lease_epoch=b.lease_epoch AND p.query_index=b.query_index
                 AND p.page=b.page AND p.status='home_complete') LIMIT 1""",scope).fetchone()
            if missing:raise ValueError('Unverified partial homepage batch')
        reader=lambda db,scope,index: shein_home_query_candidates(db,scope,index,threshold,allow_unfinished=known>=sales_known_target)
    elif homepage_only:
        from .home_collection_policy import home_query_candidates
        reader=home_query_candidates;known=known_count(db,scope,include_plus_hundred=True)
    else:
        reader=query_candidates;known=known_count(db,scope)
    if known<sales_known_target and len(queries)<9 and not plan_exhausted:raise ValueError('Search expansion required')
    merged=merge_candidates([(q,reader(db,scope,i)) for i,q in queries],prefer_sales=platform=='shein-us')
    db.execute('SAVEPOINT card_v3_freeze')
    try:
        _fence(fence)
        db.executemany('INSERT INTO card_v3_queue VALUES (?,?,?,?,?,?)',[( *scope,i,row['product_id'],_body(row)) for i,row in enumerate(merged)])
        # A meta row records a frozen empty queue too.
        db.execute('INSERT OR IGNORE INTO card_v3_meta VALUES (?,?,?,NULL)',scope)
        _fence(fence)
    except Exception:
        db.execute('ROLLBACK TO card_v3_freeze');db.execute('RELEASE card_v3_freeze');raise
    db.execute('RELEASE card_v3_freeze')
    return [row['product_id'] for row in merged]


def record_detail(db,scope,index,identity,sales_text,threshold,*,fence,homepage_only=False,visual_limit=30):
    _fence(fence)
    meta=db.execute('SELECT threshold FROM card_v3_meta WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope).fetchone()
    if not meta or type(index) is not int or index<0 or type(threshold) is not int or threshold<0:raise ValueError('Frozen task threshold required')
    if meta[0] is not None and meta[0]!=threshold:raise ValueError('Task threshold changed')
    queue=db.execute('SELECT product_id FROM card_v3_queue WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND ordinal=?',(*scope,index)).fetchone()
    if not queue or queue[0]!=identity:raise ValueError('Wrong candidate')
    value=parse_sales(sales_text);status=classify_detail(value,threshold,sales_text=sales_text,include_plus_hundred=homepage_only)
    body=_body(dict(identity=identity,sales_text=sales_text,sales_lower_bound=value,status=status))
    rows=db.execute('SELECT ordinal,body FROM card_v3_details WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY ordinal',scope).fetchall()
    if index<len(rows):
        if rows[index]!=(index,body):raise ValueError('Confirmed detail cannot change')
        return status
    if index!=len(rows):raise ValueError('Details out of order')
    eligible=sum(json.loads(row[1])['status']!='exclude' for row in rows)
    if eligible>=visual_limit:raise ValueError('Visual candidate limit reached')
    db.execute('SAVEPOINT card_v3_detail_write')
    try:
        _fence(fence);db.execute('UPDATE card_v3_meta SET threshold=? WHERE request_id=? AND plan_digest=? AND lease_epoch=?',(threshold,*scope))
        db.execute('INSERT INTO card_v3_details VALUES (?,?,?,?,?,?)',(*scope,index,identity,body))
        _fence(fence)
    except Exception:
        db.execute('ROLLBACK TO card_v3_detail_write');db.execute('RELEASE card_v3_detail_write');raise
    db.execute('RELEASE card_v3_detail_write')
    return status


def shein_card_observation(card,threshold,min_reviews,min_rating):
    from .shein_home_sales import classify_candidate
    if not isinstance(card.get('title'),str) or not card['title'].strip():
        return None
    metrics=card.get('card_metrics') or {}
    pid=card['product_id']
    observation=dict(identity='shein-us:'+pid,status='rejected',reason='metric_missing_or_ambiguous',
        detail_url=card['url'],product_id=pid,title=card['title'],category=None,visual_category_code=None,
        sold_display=None,reviews_display=metrics.get('reviews_display'),rating_display=metrics.get('rating_display'),
        match_level=None,visual_features=None,price_observation=None,listed_at=None)
    decision=classify_candidate(card,observation,min_sold=threshold,min_reviews=min_reviews,min_rating=min_rating)
    if decision in ('rating_missing','review_missing'):
        return None
    return observation


def record_shein_detail(db,scope,index,detail,threshold,min_reviews,*,fence,min_rating=None,metric_source=None,visual_limit=30):
    """Record a SHEIN review decision against the immutable selected card."""
    from .shein_home_sales import classify_candidate, parse_sales
    _fence(fence)
    meta=db.execute('SELECT threshold FROM card_v3_meta WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope).fetchone()
    if not meta or type(index) is not int or index<0 or type(threshold) is not int or threshold<0 or type(min_reviews) is not int or min_reviews<0:
        raise ValueError('Frozen task thresholds required')
    if meta[0] is not None and meta[0]!=threshold:raise ValueError('Task threshold changed')
    queued=db.execute('SELECT product_id,body FROM card_v3_queue WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND ordinal=?',(*scope,index)).fetchone()
    if not queued:raise ValueError('Wrong candidate')
    card=json.loads(queued[1])
    if card.get('product_id')!=queued[0]:raise ValueError('Wrong candidate')
    outcome=classify_candidate(card,detail,min_sold=threshold,min_reviews=min_reviews,min_rating=min_rating)
    status=outcome if outcome in ('threshold_met','supplemental') else 'exclude'
    body=_body(dict(identity=queued[0],sales_text=card.get('sales_text'),sales_lower_bound=parse_sales(card.get('sales_text')),
                    status=status,review_decision=outcome,reviews_display=detail.get('reviews_display'),min_reviews=min_reviews,
                    **(dict(metric_source=metric_source,min_rating=min_rating,rating_display=detail.get('rating_display')) if min_rating is not None else {})))
    rows=db.execute('SELECT ordinal,body FROM card_v3_details WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY ordinal',scope).fetchall()
    if rows and any(json.loads(row[1]).get('min_reviews')!=min_reviews for row in rows):raise ValueError('Review threshold changed')
    if index<len(rows):
        saved = json.loads(rows[index][1])
        failures = saved.pop('visual_failures',[])
        if failures and failures[-1]['decision']=='skipped':
            saved['status'] = saved['review_decision']
        if rows[index][0]!=index or saved!=json.loads(body):raise ValueError('Confirmed detail cannot change')
        return status
    if index!=len(rows):raise ValueError('Details out of order')
    if sum(json.loads(row[1])['status']!='exclude' for row in rows)>=visual_limit:raise ValueError('Visual candidate limit reached')
    db.execute('SAVEPOINT shein_home_detail_write')
    try:
        _fence(fence)
        db.execute('UPDATE card_v3_meta SET threshold=? WHERE request_id=? AND plan_digest=? AND lease_epoch=?',(threshold,*scope))
        db.execute('INSERT INTO card_v3_details VALUES (?,?,?,?,?,?)',(*scope,index,queued[0],body))
        _fence(fence)
    except Exception:
        db.execute('ROLLBACK TO shein_home_detail_write');db.execute('RELEASE shein_home_detail_write');raise
    db.execute('RELEASE shein_home_detail_write')
    return status


def record_visual(db,scope,ordinal,identity,decision,*,fence,homepage_rounds=False):
    _fence(fence)
    details=[json.loads(r[0]) for r in db.execute('SELECT body FROM card_v3_details WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY ordinal',scope)]
    selected=[d for d in details if d['status']!='exclude'][:None if homepage_rounds else 30]
    if type(ordinal) is not int or not 0<=ordinal<len(selected) or selected[ordinal]['identity']!=identity:raise ValueError('Wrong visual candidate')
    fields={'level','primary_matches','secondary_matches','style_matches','conflicts'}
    if not isinstance(decision,dict) or set(decision)!=fields or decision['level'] not in ('highly_similar','competitor','broad_competitor','review','reject') or any(type(decision[k]) is not int or decision[k]<0 for k in fields-{'level'}):raise ValueError('Invalid visual decision')
    body=_body(decision);rows=db.execute('SELECT ordinal,body FROM card_v3_visual WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY ordinal',scope).fetchall()
    if ordinal<len(rows):
        if rows[ordinal]!=(ordinal,body):raise ValueError('Confirmed visual decision cannot change')
        return
    if ordinal!=len(rows):raise ValueError('Visual decisions out of order')
    _fence(fence);db.execute('INSERT INTO card_v3_visual VALUES (?,?,?,?,?,?)',(*scope,ordinal,identity,body))


def record_visual_observation(db,scope,ordinal,identity,source,candidate,source_secondary,candidate_secondary,source_style,candidate_style,*,fence,strict=False,rules_version=None,homepage_rounds=False):
    from .card_sales_v3 import assess_visual
    result=assess_visual(source,candidate,source_secondary,candidate_secondary,source_style,candidate_style,strict=strict,rules_version=rules_version,homepage_rounds=homepage_rounds)
    _fence(fence)
    source_body=_body(dict(source=source,secondary=source_secondary,style=source_style))
    evidence_body=_body(dict(identity=identity,candidate=candidate,secondary=candidate_secondary,style=candidate_style,result=result,**({'strict':True} if strict else {}), **({'rules_version':rules_version} if rules_version else {})))
    prior=db.execute('SELECT body FROM card_v3_visual_source WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope).fetchone()
    if prior and prior[0]!=source_body:raise ValueError('Source visual evidence cannot change')
    previous=db.execute('SELECT body FROM card_v3_visual_evidence WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND ordinal=?',(*scope,ordinal)).fetchone()
    if previous and previous[0]!=evidence_body:raise ValueError('Visual evidence cannot change')
    fields=('level','primary_matches','secondary_matches','style_matches','conflicts')
    db.execute('SAVEPOINT card_v3_visual_write')
    try:
        record_visual(db,scope,ordinal,identity,{k:result[k] for k in fields},fence=fence,homepage_rounds=homepage_rounds)
        _fence(fence)
        db.execute('INSERT OR IGNORE INTO card_v3_visual_source VALUES (?,?,?,?)',(*scope,source_body))
        db.execute('INSERT OR IGNORE INTO card_v3_visual_evidence VALUES (?,?,?,?,?)',(*scope,ordinal,evidence_body))
        _fence(fence)
    except Exception:
        db.execute('ROLLBACK TO card_v3_visual_write');db.execute('RELEASE card_v3_visual_write')
        raise
    db.execute('RELEASE card_v3_visual_write')
    return result


def visual_budget(db, scope, plan, config):
    """Continue after the initial pass only while the formal target is unmet."""
    from .skirt_set_visual import VERSIONS
    if config.get('homepage_rounds'):
        from .card_only import WHERE, selected_count
        reviewed = db.execute('SELECT count(*) FROM card_v3_visual'+WHERE,scope).fetchone()[0]
        return reviewed + int(selected_count(db,scope) < config['result_limit'])
    base = config.get('visual_limit', 30)
    from .tiered_search import active
    if active(db,scope):
        return base
    if (db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='direct_detail_scopes'").fetchone()
            and db.execute('SELECT 1 FROM direct_detail_scopes WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope).fetchone()):
        skipped, = db.execute("""SELECT count(*) FROM card_v3_details
            WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND json_extract(body,'$.status')='exclude'
            AND json_extract(body,'$.review_decision') IN ('threshold_met','supplemental')""", scope).fetchone()
        return max(0, base - skipped)
    if plan.get('visual_rules_version') not in VERSIONS:
        return base
    where = ' WHERE request_id=? AND plan_digest=? AND lease_epoch=?'
    details = {pid: json.loads(raw)['status'] for pid, raw in
               db.execute('SELECT product_id,body FROM card_v3_details' + where, scope)}
    verdicts = list(db.execute('SELECT product_id,body FROM card_v3_visual' + where, scope))
    passed = sum(details.get(pid) == 'threshold_met'
                 and json.loads(raw)['level'] in ('highly_similar', 'competitor', 'broad_competitor')
                 for pid, raw in verdicts)
    if passed >= config['result_limit']:
        return max(base, len(verdicts))
    return min(30, base + 10)


def selection(db,scope,result_limit,*,save_all=False,primary_ordinal=None,visual_limit=30,rules_version=None,homepage_rounds=False):
    from .card_sales_v3 import assess_visual
    if type(result_limit) is not int or result_limit<1 or type(save_all) is not bool:raise ValueError('Invalid result target')
    meta=db.execute('SELECT 1 FROM card_v3_meta WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope).fetchone()
    if not meta:raise ValueError('Candidates not frozen')
    queue=db.execute('SELECT count(*) FROM card_v3_queue WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope).fetchone()[0]
    details=[json.loads(r[0]) for r in db.execute('SELECT body FROM card_v3_details WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY ordinal',scope)]
    eligible=[d for d in details if d['status']!='exclude'][:visual_limit]
    if primary_ordinal is None and len(details)<queue and len(eligible)<visual_limit:raise ValueError('Detail review incomplete')
    visual=db.execute('SELECT product_id,body FROM card_v3_visual WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY ordinal',scope).fetchall()
    if primary_ordinal is not None and not 0<=primary_ordinal<min(len(visual),len(eligible)):raise ValueError('Visual decision missing')
    if primary_ordinal is None and len(visual)!=len(eligible):raise ValueError('Visual review incomplete')
    source_row=db.execute('SELECT body FROM card_v3_visual_source WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope).fetchone()
    if visual and not source_row:raise ValueError('Visual source evidence missing')
    source=json.loads(source_row[0]) if source_row else None
    rows=[]
    for ordinal,((pid,body),detail) in enumerate(zip(visual,eligible)):
        if primary_ordinal is not None and ordinal!=primary_ordinal:continue
        if detail['identity']!=pid:raise ValueError('Visual candidate identity mismatch')
        row=dict(json.loads(body),identity=pid,sales_lower_bound=detail['sales_lower_bound'],sales_tier=detail.get('final_sales_status',detail['status']))
        proof=db.execute('SELECT body FROM card_v3_visual_evidence WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND ordinal=?',(*scope,ordinal)).fetchone()
        if not proof:raise ValueError('Visual observation evidence missing')
        observed=json.loads(proof[0])
        if observed['identity']!=pid or observed.get('rules_version')!=rules_version:
            raise ValueError('Visual observation identity or rules version mismatch')
        comparison=assess_visual(source['source'],observed['candidate'],source['secondary'],observed['secondary'],source['style'],observed['style'],strict=observed.get('strict',False),rules_version=rules_version,homepage_rounds=homepage_rounds)
        if comparison!=observed['result'] or any(row[k]!=comparison[k] for k in ('level','primary_matches','secondary_matches','style_matches','conflicts')):
            raise ValueError('Visual decision evidence mismatch')
        row['visual_comparison']=comparison
        rows.append(row)
    ranked=rank_visual(rows,expected=1 if primary_ordinal is not None else len(eligible),homepage_rounds=homepage_rounds);passed=[r for r in ranked if r['level'] in ('highly_similar','competitor','broad_competitor')]
    formal=[r for r in passed if r['sales_tier']=='threshold_met']
    return {'threshold_met':formal if save_all else formal[:result_limit],
            'supplemental':[r for r in passed if r['sales_tier']=='supplemental'],
            'review':[r for r in ranked if r['level']=='review' and r['sales_tier']!='exclude']}


def progress(db,scope,*,homepage_only=False,platform='mercado-libre-mx',threshold=None,homepage_rounds=False):
    """Derive counts from confirmed checkpoints, never from browser claims."""
    queries=db.execute('SELECT query_index,query FROM card_v3_queries WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY query_index',scope).fetchall()
    if [index for index,_ in queries]!=list(range(len(queries))):raise ValueError('Invalid query history')
    if type(homepage_only) is not bool or platform not in ('mercado-libre-mx','shein-us'):raise ValueError('Invalid collection strategy')
    if homepage_rounds:
        from .card_only import known_ids
        known = len(known_ids(db,scope,{'platform':platform}))
        started = {i for i, in db.execute('SELECT DISTINCT query_index FROM card_v3_batches WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope)}
        passes = dict(db.execute('''SELECT json_extract(q.body,'$.query'),count(DISTINCT v.product_id)
            FROM card_v3_visual v JOIN card_v3_queue q USING(request_id,plan_digest,lease_epoch,product_id)
            WHERE v.request_id=? AND v.plan_digest=? AND v.lease_epoch=? AND
            json_extract(v.body,'$.level') IN ('highly_similar','competitor','broad_competitor')
            GROUP BY json_extract(q.body,'$.query')''',scope))
    elif platform=='shein-us':
        if not homepage_only or type(threshold) is not int or threshold<0:raise ValueError('Invalid SHEIN strategy')
        from .home_collection_policy import shein_home_query_candidates,shein_known_count
        from .home_collection_policy import end_reason
        sealed=end_reason(db,scope)=='sales_target_reached'
        reader=lambda db,scope,index: shein_home_query_candidates(db,scope,index,threshold,allow_unfinished=sealed)
        known=shein_known_count(db,scope)
    elif homepage_only:
        from .home_collection_policy import home_query_candidates
        reader=home_query_candidates;known=known_count(db,scope,include_plus_hundred=True)
    else:reader=query_candidates;known=known_count(db,scope)
    selected=[];pages=[]
    for index,_ in queries:
        history=db.execute('SELECT page,status FROM card_v3_pages WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND query_index=? ORDER BY page',(*scope,index)).fetchall()
        pages.append(sum(status=='home_complete' for _,status in history) if homepage_rounds or platform=='shein-us' else len(history))
        if homepage_rounds:
            selected.append(passes.get(queries[index][1],0) if index in started or history else None)
            continue
        try:selected.append(len(reader(db,scope,index)))
        except ValueError:selected.append(None)
    details=[json.loads(row[0]) for row in db.execute('SELECT body FROM card_v3_details WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY ordinal',scope)]
    statuses=[item.get('final_sales_status',item['status']) for item in details]
    visual_done=db.execute('SELECT count(*) FROM card_v3_visual_evidence WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope).fetchone()[0]
    eligible=[row for row in details if row['status']!='exclude']
    decisions=[json.loads(row[0]) for row in db.execute('SELECT body FROM card_v3_visual WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY ordinal',scope)]
    if len(decisions)>len(eligible):raise ValueError('Invalid visual progress')
    passed={'threshold_met':0,'supplemental':0}
    for detail,decision in zip(eligible,decisions):
        if detail.get('final_sales_status')!='exclude' and decision.get('level') in ('highly_similar','competitor','broad_competitor'):passed[detail['status']]+=1
    result=dict(known_products=known,selected_per_query=selected,completed_pages=pages,
                detail_count=len(details),threshold_met=statuses.count('threshold_met'),supplemental=statuses.count('supplemental'),
                excluded=statuses.count('exclude'),visual_required=len(eligible),visual_done=visual_done,
                visual_threshold_passed=passed['threshold_met'],visual_supplemental_passed=passed['supplemental'])
    if platform=='shein-us':
        decisions=[row.get('review_decision') for row in details]
        result.update(reviews_met=sum(value in ('threshold_met','supplemental') for value in decisions),
                      reviews_below=decisions.count('review_threshold_failure'),reviews_unknown=decisions.count('review_missing'))
    if homepage_rounds and platform=='shein-us':
        from .collector_import import _number
        counts=[(_number(row.get('reviews_display')),row.get('min_reviews')) for row in details]
        result.update(reviews_met=sum(count is not None and minimum is not None and count[0]>=minimum for count,minimum in counts),
                      reviews_below=sum(count is not None and minimum is not None and count[0]<minimum for count,minimum in counts),
                      reviews_unknown=sum(count is None for count,_ in counts))
    return result

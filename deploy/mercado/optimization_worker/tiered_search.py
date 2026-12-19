"""SHEIN direct search interleaves one sealed homepage with its detail queue."""
import json
from .card_sales_v3 import merge_candidates
from .home_collection_policy import shein_home_query_candidates, record_end_reason

WHERE = ' WHERE request_id=? AND plan_digest=? AND lease_epoch=?'


def initialize(db, scope):
    db.execute('''CREATE TABLE IF NOT EXISTS shein_search_rounds (
        request_id TEXT, plan_digest TEXT, lease_epoch INTEGER, query_index INTEGER, baseline INTEGER,
        PRIMARY KEY(request_id,plan_digest,lease_epoch,query_index))''')
    db.execute('INSERT OR IGNORE INTO shein_search_rounds VALUES (?,?,?,?,0)', (*scope,0))


def active(db, scope):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='shein_search_rounds'").fetchone()
                and db.execute('SELECT 1 FROM shein_search_rounds'+WHERE,scope).fetchone())


def continuous_progress(db, scope, photo_scope, groups, query_count):
    """Read the counters and their current candidate membership in one transaction."""
    from .interactive_dispatcher import ContinuousSearchProgress
    def count(table):
        return db.execute('SELECT count(*) FROM ' + table + WHERE, scope).fetchone()[0]
    committed = 0
    batches = count('card_v3_batches')
    pages = count('card_v3_pages')
    if (db.execute("SELECT 1 FROM sqlite_master WHERE name='ranked_state'").fetchone()
            and db.execute('SELECT 1 FROM ranked_state WHERE request=? AND plan=? AND epoch=?',scope).fetchone()):
        from .ranked_pool import state
        from .ranked_rounds import child
        from .domain import global_pool
        saved = state(db,scope)
        if global_pool.active(saved['policy']):
            from .ranked_pool import items
            committed = len(saved.get('rounds', [])) + sum(bool(r.get('unavailable')) for r in items(db, scope))
        for code in saved['policy']['sorts']:
            if code != 'default':
                key = child(scope,code)
                batches += db.execute('SELECT count(*) FROM card_v3_batches'+WHERE,key).fetchone()[0]
                pages += db.execute('SELECT count(*) FROM card_v3_pages'+WHERE,key).fetchone()[0]
    details = count('card_v3_details')
    visual = count('card_v3_visual_evidence')
    if details and not batches:
        raise ValueError('Continuous details require confirmed search batches')
    orphan = db.execute("""SELECT 1 FROM card_v3_details AS d LEFT JOIN card_v3_queue AS q
        USING(request_id, plan_digest, lease_epoch, ordinal, product_id)
        WHERE d.request_id=? AND d.plan_digest=? AND d.lease_epoch=? AND q.product_id IS NULL LIMIT 1""", scope).fetchone()
    missing_detail = db.execute("""SELECT 1 FROM card_v3_visual_evidence AS v
        LEFT JOIN card_v3_details AS d ON d.request_id=v.request_id AND d.plan_digest=v.plan_digest
        AND d.lease_epoch=v.lease_epoch AND d.product_id=json_extract(v.body,'$.identity')
        WHERE v.request_id=? AND v.plan_digest=? AND v.lease_epoch=? AND d.product_id IS NULL LIMIT 1""", scope).fetchone()
    if orphan or missing_detail:
        raise ValueError('Continuous progress candidate identity mismatch')
    photos = db.execute('SELECT count(*) FROM visual_photos WHERE scope=? AND sha IS NOT NULL',
                        (photo_scope,)).fetchone()[0]
    released = db.execute("""SELECT coalesce(sum(json_extract(f.value,'$.released_photos')),0)
        FROM card_v3_details d, json_each(d.body,'$.visual_failures') f
        WHERE request_id=? AND plan_digest=? AND lease_epoch=?
        AND json_extract(f.value,'$.decision')='skipped'""", scope).fetchone()[0]
    return ContinuousSearchProgress((groups, details, photos + released, 5 + query_count, batches + pages + details + visual + committed))


def next_stage(db, scope, terms, config, known, fence, *, require_manifest=False, pending=None, reconcile=False):
    index, baseline = db.execute('SELECT query_index,baseline FROM shein_search_rounds'+WHERE+
                                 ' ORDER BY query_index DESC LIMIT 1',scope).fetchone()
    page = db.execute('SELECT status FROM card_v3_pages'+WHERE+' AND query_index=?',(*scope,index)).fetchone()
    if config.get('sort_only'):
        if page:
            return dict(stage='sort_complete')
        return dict(stage='awaiting_term' if pending else 'search',query_index=index)
    if config.get('homepage_rounds'):
        from .card_only import next_round
        return next_round(db,scope,terms,config,index,known,fence,page=page[0] if page else False,pending=pending)
    if not page and not pending and (require_manifest or known-baseline < config['sales_known_target']):
        return dict(stage='search',query_index=index)
    if not page and not pending:
        last = db.execute('SELECT observed_url,operation_id FROM shein_direct_search_reads_v1'+WHERE+
                          ' AND query_index=? ORDER BY batch_index DESC LIMIT 1',(*scope,index)).fetchone()
        if not last:
            raise ValueError('Missing verified search batch')
        db.execute('INSERT INTO card_v3_pages VALUES (?,?,?,?,?,?)',(*scope,index,1,'shein_partial'))
        db.execute('INSERT INTO card_v3_page_evidence VALUES (?,?,?,?,?,?,?,?,?)',
                   (*scope,index,1,last[0],last[1][:32],'{"source":"direct_search_target"}',1))
    if config.get('card_only'):
        if pending:
            return dict(stage='awaiting_term',term_id=pending[0],confirmed=pending[1])
        from .card_only import next_round
        return next_round(db,scope,terms,config,index,known,fence)
    rows = shein_home_query_candidates(db,scope,index,config['min_sold'],allow_unfinished=bool(pending))
    ranked = merge_candidates([(terms[index],rows)],prefer_sales=True)
    if reconcile:
        _reconcile(db,scope,terms[index],config)
    existing = {pid for pid, in db.execute('SELECT product_id FROM card_v3_queue'+WHERE,scope)}
    additions = [row for row in ranked if row['product_id'] not in existing]
    db.executemany('INSERT INTO card_v3_queue VALUES (?,?,?,?,?,?)',
                   [(*scope,len(existing)+i,r['product_id'],json.dumps(r,ensure_ascii=False))
                    for i,r in enumerate(additions)])
    db.execute('INSERT OR IGNORE INTO card_v3_meta VALUES (?,?,?,NULL)',scope)
    detail_count, eligible = db.execute(
        "SELECT count(*),count(CASE WHEN json_extract(body,'$.status')!='exclude' THEN 1 END) FROM card_v3_details"+WHERE,scope).fetchone()
    done, = db.execute('SELECT count(*) FROM card_v3_visual_evidence'+WHERE,scope).fetchone()
    if done < eligible or (done < config['visual_limit'] and detail_count < len(existing)+len(additions)):
        return dict(stage='detail',known_products=known)
    if pending:
        return dict(stage='awaiting_term',known_products=known,term_id=pending[0],confirmed=pending[1])
    if done >= config['visual_limit'] or index+1 == len(terms):
        reason = 'visual_limit_reached' if done>=config['visual_limit'] else 'terms_exhausted'
        record_end_reason(db,scope,reason,fence=fence)
        return dict(stage='finished',known_products=known,end_reason=reason)
    db.execute('INSERT INTO shein_search_rounds VALUES (?,?,?,?,?)',(*scope,index+1,known))
    return dict(stage='search',query_index=index+1)

def _reconcile(db, scope, query, config):
    """Rebuild the unreviewed tail; keep completed visual ordinals stable."""
    from .shein_home_sales import classify_candidate, rank_cards
    ledger = list(db.execute('SELECT ordinal,product_id,body FROM card_v3_queue'+WHERE+
                             ' ORDER BY ordinal',scope))
    if not ledger:
        return
    reviewed = {i:json.loads(body) for i,body in db.execute('SELECT ordinal,body FROM card_v3_details'+WHERE,scope)}
    # Earlier rounds only advance after their detail queues have been consumed.
    db.execute("DELETE FROM card_v3_queue"+WHERE+" AND ordinal>=? AND json_extract(body,'$.query')=?",
               (*scope,len(reviewed),query))
    groups = {}
    for body, in db.execute('SELECT body FROM card_v3_batches'+WHERE+' ORDER BY rowid',scope):
        for card in json.loads(body):
            groups.setdefault(card['product_id'],[]).append(card)
    for ordinal,pid,raw in ledger:
        if ordinal not in reviewed:
            continue
        previous = json.loads(raw)
        detail = reviewed[ordinal]
        evidence = groups.get(pid,[])
        # Include previously processed cards that fell outside the final top 30.
        consistent = rank_cards(evidence,threshold=config['min_sold'],limit=1)
        candidate = previous if not consistent else dict(previous,**consistent[0])
        if not consistent and detail.get('review_decision') in ('threshold_met','supplemental'):
            visual = db.execute('SELECT 1 FROM card_v3_visual'+WHERE+' AND product_id=?',(*scope,pid)).fetchone()
            detail['final_sales_status']='exclude'
            if not visual:
                detail['status']='exclude'
            detail['review_decision']='sales_conflict'
        elif consistent and candidate['sales_text']!=previous['sales_text']:
            observed = db.execute('SELECT body FROM card_v3_detail_observations'+WHERE+
                                  ' AND ordinal=?',(*scope,ordinal)).fetchone()
            if not observed:
                continue
            outcome = classify_candidate(candidate,json.loads(observed[0]),min_sold=config['min_sold'],
                                         min_reviews=config['min_reviews'],min_rating=config['min_rating'])
            if outcome not in ('threshold_met','supplemental'):
                continue
            detail.update(review_decision=outcome,sales_text=candidate['sales_text'],
                          sales_lower_bound=candidate['sales_lower_bound'])
            if detail['status']!='exclude':
                detail['status']=outcome
            db.execute('UPDATE card_v3_queue SET body=?'+WHERE+' AND ordinal=?',
                       (json.dumps(candidate),*scope,ordinal))
        else:
            continue
        db.execute('UPDATE card_v3_details SET body=?'+WHERE+' AND ordinal=?',(json.dumps(detail),*scope,ordinal))

"""Scheduling policy for a versioned homepage-only collection."""


def initialize_end_reason(db):
    db.execute('''CREATE TABLE IF NOT EXISTS home_collection_end (
        request_id TEXT NOT NULL,plan_digest TEXT NOT NULL,lease_epoch INTEGER NOT NULL,
        reason TEXT NOT NULL,PRIMARY KEY(request_id,plan_digest,lease_epoch))''')


def record_end_reason(db,scope,reason,*,fence):
    if reason not in ('sales_target_reached','query_limit','terms_exhausted','visual_limit_reached','result_limit_reached','ranked_high','ranked_budget','ranked_stable') or not callable(fence) or fence() is not True:
        raise ValueError('Invalid homepage completion reason')
    initialize_end_reason(db)
    row=db.execute('SELECT reason FROM home_collection_end WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope).fetchone()
    if row:
        if row[0]!=reason:raise ValueError('Homepage completion reason changed')
        return
    db.execute('INSERT INTO home_collection_end VALUES (?,?,?,?)',(*scope,reason))
    if fence() is not True:raise ValueError('Active lease required')


def end_reason(db,scope):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='home_collection_end'").fetchone():
        return None
    row=db.execute('SELECT reason FROM home_collection_end WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope).fetchone()
    return row[0] if row else None


def shein_anchor_index(db,scope):
    """Return the most recent query with durable card evidence for a frozen search."""
    row=db.execute("""SELECT max(query_index) FROM card_v3_batch_evidence
        WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND page=1""",scope).fetchone()
    return row[0]


def next_home_query(db,scope):
    if not isinstance(scope,tuple) or len(scope)!=3:raise ValueError('Invalid collection scope')
    pages=db.execute('SELECT query_index,page,status FROM card_v3_pages WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope).fetchall()
    if any(page!=1 or status not in ('home_complete','shein_partial','mercado_partial') for _,page,status in pages):
        raise ValueError('Invalid homepage completion')
    queries=db.execute('SELECT query_index FROM card_v3_queries WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY query_index',scope).fetchall()
    if [row[0] for row in queries]!=list(range(len(queries))):raise ValueError('Invalid query sequence')
    if any(index not in range(len(queries)) for index,_,_ in pages):raise ValueError('Unknown homepage query')
    done={index for index,_,_ in pages}
    if end_reason(db,scope)=='sales_target_reached':return None
    for index, in queries:
        if index not in done:return (index,1)
    return None


def home_query_candidates(db,scope,index):
    from .card_sales_v3_checkpoints import _observations
    from .card_sales_v3 import rank_per_query, resolve_sales
    row=db.execute('SELECT status FROM card_v3_pages WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND query_index=? AND page=1',(*scope,index)).fetchone()
    if not row or row[0]!='home_complete':
        raise ValueError('Homepage incomplete')
    if db.execute('SELECT 1 FROM card_v3_pages WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND page<>1',scope).fetchone():
        raise ValueError('Invalid later page')
    all_cards=list(_observations(db,scope)); grouped={}
    for card in all_cards:grouped.setdefault(card['product_id'],[]).append(card.get('sales_text') if card['sales_status']=='known' else None)
    conflicts={pid for pid,labels in grouped.items() if resolve_sales(labels,include_plus_hundred=True)['status']=='conflict'}
    return rank_per_query([c for c in _observations(db,scope,index) if c['product_id'] not in conflicts],include_plus_hundred=True)


def shein_home_query_candidates(db,scope,index,threshold,*,allow_unfinished=False):
    """Select SHEIN cards after the homepage and cross-query evidence are sealed."""
    import json
    from .shein_home_sales import rank_cards
    row=db.execute('SELECT status FROM card_v3_pages WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND query_index=? AND page=1',(*scope,index)).fetchone()
    if (row not in (('home_complete',),('shein_partial',)) and not (allow_unfinished and row is None)) or db.execute('SELECT 1 FROM card_v3_pages WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND page<>1',scope).fetchone():
        raise ValueError('Homepage incomplete or invalid')
    grouped={}; own=[]; sequence=0
    for query_index,body in db.execute('SELECT query_index,body FROM card_v3_batches WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY rowid',scope):
        for card in json.loads(body):
            sequence+=1
            card=dict(card,first_seen=sequence,observed_order=sequence)
            if card.get('sales_status') in ('missing','ambiguous','conflict'):
                card['sales_text']=None
            grouped.setdefault(card['product_id'],[]).append(card)
            if query_index==index:own.append(card)
    valid={pid for pid,cards in grouped.items() if rank_cards(cards,threshold=threshold,limit=1)}
    return rank_cards([card for card in own if card['product_id'] in valid],threshold=threshold,limit=30)


def shein_known_count(db,scope):
    return len(shein_known_ids(db,scope))


def shein_known_ids(db,scope,*,before=None,batch=0):
    import json,re
    from .shein_home_sales import parse_sales
    grouped={}
    sql = 'SELECT body FROM card_v3_batches WHERE request_id=? AND plan_digest=? AND lease_epoch=?'
    if before is not None:
        sql += ' AND (query_index<? OR (query_index=? AND batch_index<?))'
    for body, in db.execute(sql,scope if before is None else (*scope,before,before,batch)):
        for card in json.loads(body):
            if card.get('sales_status') in ('missing','ambiguous','conflict'):continue
            text=card.get('sales_text');value=parse_sales(text)
            if value is None:continue
            lower=101 if value==100 and '+' in text else value
            upper=None if '+' in text or re.search(r'k\s*\+?\s+sold\s*$',text,re.I) else value
            grouped.setdefault(card['product_id'],[]).append((lower,upper))
    known=set()
    for pid,intervals in grouped.items():
        lower=max(x[0] for x in intervals)
        upper=min((x[1] for x in intervals if x[1] is not None),default=None)
        if upper is None or lower<=upper:known.add(pid)
    return known


def next_home_action(completed, known_products, terms_exhausted, *, sales_known_target=30):
    if (not isinstance(completed,list) or not 3<=len(completed)<=9
            or any(type(x) is not bool for x in completed)
            or type(known_products) is not int or known_products<0
            or type(terms_exhausted) is not bool):
        raise ValueError('Invalid homepage collection state')
    for index,done in enumerate(completed):
        if not done:return {'action':'collect','query_index':index,'page':1}
    if known_products>=sales_known_target:return {'action':'freeze','reason':'sales_target_reached'}
    if len(completed)>=9:return {'action':'freeze','reason':'query_limit'}
    if terms_exhausted:return {'action':'freeze','reason':'terms_exhausted'}
    return {'action':'expand','remaining':9-len(completed)}

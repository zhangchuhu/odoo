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


def next_stage(db, scope, terms, config, known, fence):
    index, baseline = db.execute('SELECT query_index,baseline FROM shein_search_rounds'+WHERE+
                                 ' ORDER BY query_index DESC LIMIT 1',scope).fetchone()
    page = db.execute('SELECT status FROM card_v3_pages'+WHERE+' AND query_index=?',(*scope,index)).fetchone()
    if not page and known-baseline < config['sales_known_target']:
        return dict(stage='search',query_index=index)
    if not page:
        last = db.execute('SELECT observed_url,operation_id FROM shein_direct_search_reads_v1'+WHERE+
                          ' AND query_index=? ORDER BY batch_index DESC LIMIT 1',(*scope,index)).fetchone()
        if not last:
            raise ValueError('Missing verified search batch')
        db.execute('INSERT INTO card_v3_pages VALUES (?,?,?,?,?,?)',(*scope,index,1,'shein_partial'))
        db.execute('INSERT INTO card_v3_page_evidence VALUES (?,?,?,?,?,?,?,?,?)',
                   (*scope,index,1,last[0],last[1][:32],'{"source":"direct_search_target"}',1))
    # Rank only when sealing a round. Never rewrite a previously processed card.
    existing = {pid for pid, in db.execute('SELECT product_id FROM card_v3_queue'+WHERE,scope)}
    rows = shein_home_query_candidates(db,scope,index,config['min_sold'])
    additions = [r for r in merge_candidates([(terms[index], rows)],prefer_sales=True)
                 if r['product_id'] not in existing]
    db.executemany('INSERT INTO card_v3_queue VALUES (?,?,?,?,?,?)',
                   [(*scope,len(existing)+i,r['product_id'],json.dumps(r,ensure_ascii=False))
                    for i,r in enumerate(additions)])
    db.execute('INSERT OR IGNORE INTO card_v3_meta VALUES (?,?,?,NULL)',scope)
    detail_count, eligible = db.execute(
        "SELECT count(*),count(CASE WHEN json_extract(body,'$.status')!='exclude' THEN 1 END) FROM card_v3_details"+WHERE,scope).fetchone()
    done, = db.execute('SELECT count(*) FROM card_v3_visual_evidence'+WHERE,scope).fetchone()
    if done < eligible or (done < config['visual_limit'] and detail_count < len(existing)+len(additions)):
        return dict(stage='detail',known_products=known)
    if done >= config['visual_limit'] or index+1 == len(terms):
        reason = 'visual_limit_reached' if done>=config['visual_limit'] else 'terms_exhausted'
        record_end_reason(db,scope,reason,fence=fence)
        return dict(stage='finished',known_products=known,end_reason=reason)
    db.execute('INSERT INTO shein_search_rounds VALUES (?,?,?,?,?)',(*scope,index+1,known))
    return dict(stage='search',query_index=index+1)

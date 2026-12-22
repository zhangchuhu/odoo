"""Copy authorized durable business observations, never browser receipts."""
import hashlib
import json
import sqlite3
import time
from datetime import datetime,timezone

TABLES=('card_v3_queries','card_v3_batches','card_v3_batch_evidence','card_v3_pages','card_v3_navigation','card_v3_page_evidence','card_v3_queue','card_v3_details','card_v3_detail_observations',
        'card_v3_visual','card_v3_meta','card_v3_visual_source','card_v3_visual_evidence','home_collection_end')


def validate_source_receipts(db,scope,*,verify_photo=None,homepage_only=False,platform='mercado-libre-mx',_lineage=None,_verified=None):
    """Require recent historical query and page proofs before copying business data."""
    if type(homepage_only) is not bool or platform not in ('mercado-libre-mx','shein-us') or (platform=='shein-us' and not homepage_only):raise ValueError('Invalid collection strategy')
    lineage=set() if _lineage is None else set(_lineage)
    verified=set() if _verified is None else _verified
    if scope in lineage or len(lineage)>=32:raise ValueError('Invalid recovery lineage')
    if scope in verified:return True
    lineage.add(scope)
    now=datetime.now(timezone.utc)
    queries=dict(db.execute('SELECT query_index,query FROM card_v3_queries WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope))
    try:
        receipts=[json.loads(row[0]) for row in db.execute('SELECT body FROM accepted_receipts WHERE request_id=?',(scope[0],))]
        proofs=[(nonce,json.loads(body),datetime.fromisoformat(stamp)) for nonce,body,stamp in db.execute('SELECT nonce,body,issued_at FROM card_v3_receipt_challenges WHERE used=1')]
    except (sqlite3.Error,ValueError,TypeError) as exc:raise ValueError('Historical browser evidence missing') from exc
    pages=set(db.execute('SELECT DISTINCT query_index,page FROM card_v3_batches WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope))
    pages.update(db.execute('SELECT query_index,page FROM card_v3_pages WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope))
    if homepage_only:
        if any(page!=1 for _,page in pages):raise ValueError('Homepage recovery cannot include later pages')
        if db.execute("SELECT 1 FROM card_v3_pages WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND status NOT IN ('home_complete',?)",(*scope,'shein_partial' if platform=='shein-us' else 'home_complete')).fetchone():raise ValueError('Invalid homepage history')
    batches=db.execute('''SELECT e.screenshot_sha,e.screenshot_file FROM card_v3_batches b LEFT JOIN card_v3_batch_evidence e
        USING (request_id,plan_digest,lease_epoch,query_index,page,batch_index)
        WHERE b.request_id=? AND b.plan_digest=? AND b.lease_epoch=?''',scope).fetchall()
    for sha,filename in batches:
        if not sha or not filename or not callable(verify_photo):raise ValueError('Historical card screenshot missing')
        verify_photo(filename,sha)
    for index,page in pages:
        query=queries.get(index)
        version=6 if platform=='shein-us' else 5 if homepage_only else 4
        matching=[r for r in receipts if r.get('version')==version and r.get('platform')==platform and r.get('request_id')==scope[0] and r.get('plan_digest')==scope[1] and r.get('lease_epoch')==scope[2] and r.get('query_index')==index and r.get('query')==query]
        accepted=[]
        for r in matching:
            try:
                stamp=datetime.fromisoformat(r['observed_at'].replace('Z','+00:00'))
                if 0<=(now-stamp).total_seconds()<86400:accepted.append(r)
            except (TypeError,ValueError,KeyError):continue
        def valid(proof,stamp):
            try:age=(now-stamp).total_seconds()
            except TypeError:return False
            return (0<=age<86400 and proof.get('request_id')==scope[0] and proof.get('plan_digest')==scope[1]
                    and proof.get('lease_epoch')==scope[2] and proof.get('query_index')==index and proof.get('page')==page
                    and proof.get('query')==query and any(all(proof.get(k)==r.get(k) for k in ('tab_id','window_id','session_id')) for r in accepted))
        current=[(nonce,proof) for nonce,proof,stamp in proofs if valid(proof,stamp)]
        if not current and homepage_only:
            # Restored checkpoints deliberately have no reusable browser receipts.
            # Follow their authorized lineage and require the copied page to be
            # byte-for-byte identical to the independently verified source.
            try:
                source=db.execute('SELECT source_request,source_digest,source_epoch FROM card_v3_lineage WHERE request_id=? AND plan_digest=? AND lease_epoch=?',scope).fetchone()
            except sqlite3.Error:source=None
            if not source or type(source[2]) is not int or not 0<source[2]<scope[2]:
                raise ValueError('Historical page proof missing or stale')
            original_query=db.execute('SELECT query FROM card_v3_queries WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND query_index=?',(*source,index)).fetchone()
            if not original_query or original_query[0]!=query:raise ValueError('Recovered page query changed')
            for table in ('card_v3_batches','card_v3_batch_evidence','card_v3_pages','card_v3_page_evidence'):
                columns=[row[1] for row in db.execute('PRAGMA table_info('+table+')')][3:]
                fields=','.join(columns)
                where=' WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND query_index=? AND page=? ORDER BY rowid'
                if db.execute('SELECT '+fields+' FROM '+table+where,(*scope,index,page)).fetchall()!=db.execute('SELECT '+fields+' FROM '+table+where,(*source,index,page)).fetchall():
                    raise ValueError('Recovered page evidence changed')
            validate_source_receipts(db,tuple(source),verify_photo=verify_photo,homepage_only=True,platform=platform,_lineage=lineage,_verified=verified)
            continue
        if not current:raise ValueError('Historical page proof missing or stale')
        evidence=db.execute('SELECT page_url,receipt_nonce FROM card_v3_page_evidence WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND query_index=? AND page=?',(*scope,index,page)).fetchone()
        ended=db.execute('SELECT 1 FROM card_v3_pages WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND query_index=? AND page=?',(*scope,index,page)).fetchone()
        if ended and (not evidence or not any(nonce==evidence[1] and proof.get('page_url')==evidence[0] for nonce,proof in current)):
            raise ValueError('Historical page end proof missing')
    verified.add(scope)
    return True


def validate_direct_reads(db, scope, verify_photo, platform='shein-us', *, fresh_from=0):
    """Check every saved viewport and term boundary against its original read."""
    from .domain import canonical_hash
    from .card_only import sales_parser
    from .direct_search import WHERE, search_page_matches
    parse_sales=sales_parser(platform)
    ancestors = [scope]
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='card_v3_lineage'").fetchone():
        while len(ancestors) < 32:
            prior = db.execute('SELECT source_request,source_digest,source_epoch FROM card_v3_lineage'+WHERE,
                               ancestors[-1]).fetchone()
            if not prior:
                break
            if not 0 < prior[2] < ancestors[-1][2]:
                raise ValueError('Invalid direct recovery lineage')
            ancestors.append(prior)
    queries = dict(db.execute('SELECT query_index,query FROM card_v3_queries'+WHERE,scope))
    seen_batches, seen_pages = set(), set()
    rows = db.execute('SELECT operation_id,digest,query_index,batch_index,observed_url,obs_json,screenshot_sha,observed_at '
                      'FROM shein_direct_search_reads_v1'+WHERE,scope)
    for op, digest, index, batch, url, body, sha, stamp in rows:
        obs = json.loads(body)
        at = datetime.fromisoformat(stamp)
        if at.tzinfo is None or not 0 <= (datetime.now(timezone.utc)-at).total_seconds() < (86400 if index>=fresh_from else float('inf')):
            raise ValueError('Stale direct search observation')
        if (op not in {canonical_hash([*key,index,batch]) for key in ancestors}
                or op != obs['operation_id'] or digest != canonical_hash([obs,sha]) or url != obs['page_url']
                or not search_page_matches(url,obs['search_query'],queries[index],platform)):
            raise ValueError('Invalid direct search receipt')
        verify_photo(sha+'.jpg',sha)
        if obs['observations']:
            expected = [dict(r,sales_status='known' if parse_sales(r.get('sales_text')) is not None else 'missing')
                        for r in obs['observations']]
            stored = db.execute('SELECT b.body,e.screenshot_sha,e.screenshot_file,e.width,e.height FROM card_v3_batches b '
                                'JOIN card_v3_batch_evidence e USING(request_id,plan_digest,lease_epoch,query_index,page,batch_index) '
                                +WHERE+' AND query_index=? AND page=1 AND batch_index=?',(*scope,index,batch)).fetchone()
            from .direct_search import clip_viewport_rounding
            if stored:
                expected = [clip_viewport_rounding(row,stored[3],stored[4]) for row in expected]
            if not stored or json.loads(stored[0]) != expected or stored[1:3] != (sha,sha+'.jpg'):
                raise ValueError('Direct viewport differs from receipt')
            seen_batches.add((index,1,batch))
        if obs.get('end') is True or obs.get('no_results') is True:
            end = db.execute('SELECT page_url,receipt_nonce FROM card_v3_page_evidence'+WHERE+
                             ' AND query_index=? AND page=1',(*scope,index)).fetchone()
            if end != (url,op[:32]):
                raise ValueError('Direct page boundary differs from receipt')
            seen_pages.add((index,1,'home_complete'))
    from .tiered_search import active
    if active(db,scope):
        for index,url,nonce in db.execute(
                'SELECT p.query_index,e.page_url,e.receipt_nonce FROM card_v3_pages p JOIN card_v3_page_evidence e '
                'USING(request_id,plan_digest,lease_epoch,query_index,page) '+WHERE+" AND p.status='shein_partial'",scope):
            last=db.execute('SELECT observed_url,operation_id FROM shein_direct_search_reads_v1'+WHERE+
                            ' AND query_index=? ORDER BY batch_index DESC LIMIT 1',(*scope,index)).fetchone()
            if not last or last[0]!=url or last[1][:32]!=nonce:
                raise ValueError('Unverified tier boundary')
            seen_pages.add((index,1,'shein_partial'))
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='shein_term_runs'").fetchone():
        for token,index,start,confirmed,reason in db.execute(
                'SELECT term_id,query_index,start_batch,confirmed,reason FROM shein_term_runs'+WHERE,scope):
            tokens = {canonical_hash(['term',*key,index,start]) for key in ancestors}
            failed = db.execute("SELECT term_id FROM shein_term_runs"+WHERE+
                                " AND query_index=? AND start_batch=? AND reason IN ('viewport_read_failure','viewport_timeout')",
                                (*scope,index,start)).fetchall()
            tokens |= {canonical_hash(['viewport-retry',row[0]]) for row in failed if row[0] in tokens}
            if (index not in queries or token not in tokens
                    or not 0 <= start <= confirmed):
                raise ValueError('Invalid recovered search term')
            if start == confirmed == 0 and reason in ('read_failure','no_progress','timeout'):
                if any(i == index for i,_,_ in seen_batches):
                    raise ValueError('Empty term conflicts with saved batches')
                seen_pages.add((index,1,'shein_partial'))
    if platform == 'mercado-libre-mx':
        for index, in db.execute("SELECT query_index FROM card_v3_pages"+WHERE+" AND status='mercado_partial'",scope):
            last, = db.execute('SELECT max(batch_index) FROM shein_direct_search_reads_v1'+WHERE+
                               ' AND query_index=?',(*scope,index)).fetchone()
            cursor = 0 if last is None else last+1
            failures = {r[0] for r in db.execute('SELECT term_id FROM shein_term_runs'+WHERE+
                        " AND query_index=? AND start_batch=? AND confirmed=? AND reason IN ('viewport_read_failure','viewport_timeout')",
                        (*scope,index,cursor,cursor))}
            if not any({base,canonical_hash(['viewport-retry',base])} <= failures
                       for base in (canonical_hash(['term',*key,index,cursor]) for key in ancestors)):
                raise ValueError('Missing Mercado partial homepage failure evidence')
            seen_pages.add((index,1,'mercado_partial'))
    batches = set(db.execute('SELECT query_index,page,batch_index FROM card_v3_batches'+WHERE,scope))
    pages = set(db.execute('SELECT query_index,page,status FROM card_v3_pages'+WHERE,scope))
    if batches != seen_batches or pages != seen_pages:
        raise ValueError('Missing direct search receipt')
    return ancestors


def restore_scope(db,source,target,source_plan_hash,target_plan_hash,*,authorize,fence,direct=False):
    if (not isinstance(source,tuple) or not isinstance(target,tuple) or len(source)!=3 or len(target)!=3
            or source==target or type(source[2]) is not int or type(target[2]) is not int or not 0<source[2]<target[2]
            or not source_plan_hash or source_plan_hash!=target_plan_hash or not callable(authorize) or authorize() is not True
            or not callable(fence) or fence() is not True):raise ValueError('Recovery authorization mismatch')
    from .home_collection_policy import initialize_end_reason
    initialize_end_reason(db)
    db.execute('''CREATE TABLE IF NOT EXISTS card_v3_lineage (request_id TEXT,plan_digest TEXT,lease_epoch INTEGER,
        source_request TEXT,source_digest TEXT,source_epoch INTEGER,content_hash TEXT,
        PRIMARY KEY(request_id,plan_digest,lease_epoch))''')
    export={}
    tables = TABLES + ('shein_direct_search_reads_v1',) if direct else TABLES
    from .tiered_search import active
    if direct and active(db,source):
        tables += ('shein_search_rounds',)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='shein_term_runs'").fetchone():
            term_rows = db.execute('SELECT 1 FROM shein_term_runs WHERE request_id=? AND plan_digest=? '
                                   'AND lease_epoch=? LIMIT 1', source).fetchone()
            if term_rows:
                tables += ('shein_term_runs','shein_term_packets')
    for table in tables:
        columns=[r[1] for r in db.execute('PRAGMA table_info('+table+')')]
        if columns[:3]!=['request_id','plan_digest','lease_epoch']:raise ValueError('Recovery schema missing')
        export[table]=db.execute('SELECT * FROM '+table+' WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY rowid',source).fetchall()
    confirmations_exist=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shein_confirmations'").fetchone()
    if confirmations_exist:
        where=' WHERE request_id=? AND plan_digest=? AND lease_epoch=?'
        rows=db.execute('SELECT request_id,plan_digest,lease_epoch,stage,identity,confirmed_at FROM shein_confirmations'+where+' ORDER BY stage,identity',source).fetchall()
        completed_searches={str(row[3]+1) for row in export['card_v3_pages'] if row[4:]==(1,'home_complete')}
        observed_ordinals={row[3] for row in export['card_v3_detail_observations']}
        completed_details={row[4] for row in export['card_v3_details'] if row[3] in observed_ordinals}
        for _,_,_,stage,identity,stamp in rows:
            valid_identity=((stage=='search' and identity in completed_searches)
                            or (stage=='detail' and identity in completed_details))
            if not valid_identity or not isinstance(stamp,str):
                raise ValueError('Invalid SHEIN confirmation')
            at=datetime.fromisoformat(stamp)
            if at.tzinfo is None or at>datetime.now(timezone.utc):
                raise ValueError('Invalid SHEIN confirmation time')
        # Omit absent confirmations so legacy lineage hashes remain identical.
        if rows:
            export['shein_confirmations']=rows
    from .shein_navigation_failure import initialize
    initialize(db)
    nav_table='shein_navigation_failures'
    nav=db.execute('SELECT * FROM '+nav_table+' WHERE request_id=? AND plan_digest=? AND lease_epoch=? ORDER BY rowid',source).fetchall()
    if nav:
        export[nav_table]=nav
    if not export['card_v3_queries']:raise ValueError('Recovery source is empty')
    digest=hashlib.sha256(json.dumps(export,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    prior=db.execute('SELECT source_request,source_digest,source_epoch,content_hash FROM card_v3_lineage WHERE request_id=? AND plan_digest=? AND lease_epoch=?',target).fetchone()
    if prior:
        if prior!=(*source,digest):raise ValueError('Recovery lineage changed')
        return {'restored':True,'requires_browser_reconfirmation':True}
    if (db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='accepted_receipts'").fetchone()
            and db.execute('SELECT 1 FROM accepted_receipts WHERE request_id=? LIMIT 1',(target[0],)).fetchone()):
        raise ValueError('Target browser session already started')
    target_tables = tables + ('shein_confirmations',) if confirmations_exist else tables
    for table in (*target_tables,nav_table):
        if db.execute('SELECT 1 FROM '+table+' WHERE request_id=? AND plan_digest=? AND lease_epoch=? LIMIT 1',target).fetchone():
            raise ValueError('Target has existing progress')
    db.execute('SAVEPOINT card_v3_recovery')
    try:
        renew_after = time.monotonic() + 10
        for table, rows in export.items():
            for start in range(0, len(rows), 100):
                if time.monotonic() >= renew_after:
                    if fence() is not True:
                        raise ValueError('Active lease required')
                    renew_after = time.monotonic() + 10
                batch = rows[start:start + 100]
                placeholders = ','.join('?' for _ in batch[0])
                db.executemany(f'INSERT INTO {table} VALUES ({placeholders})',
                               ((*target, *row[3:]) for row in batch))
        if fence() is not True:raise ValueError('Active lease required')
        db.execute('INSERT INTO card_v3_lineage VALUES (?,?,?,?,?,?,?)',(*target,*source,digest))
    except Exception:
        db.execute('ROLLBACK TO card_v3_recovery');db.execute('RELEASE card_v3_recovery');raise
    db.execute('RELEASE card_v3_recovery')
    return {'restored':True,'requires_browser_reconfirmation':True}

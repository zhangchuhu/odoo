"""One immutable candidate set per term. All mutations use the caller's fenced transaction."""
import json
from . import ranked_pool as pool
from .card_only import WHERE, evidence, known_ids, sales_parser
from .domain import canonical_hash, homepage_selection as hp


def decide(state, rows):
    ids = [r['identity'] for r in rows]
    if len(ids) != len(state['expected']) or set(ids) != set(state['expected']):
        raise ValueError('Sealed candidate list changed')
    if state.get('reservation'):
        return 'visual_batch'
    if all('score' in r or r.get('unavailable') for r in rows):
        return 'round_end'
    if state['elapsed'] >= state['policy']['soft'] + state.get('extension', 0):
        return 'paused'
    return 'visual_batch'


def seal_page(db, scope, state, config, fence):
    from .ranked_rounds import child
    index = state['term']
    policy = state['policy']
    entries, pages = [], []
    for code in policy['sorts']:
        source = scope if code == 'default' else child(scope, code)
        coords = (*source, index)
        if db.execute('SELECT status FROM card_v3_pages'+WHERE+' AND query_index=? AND page=1',
                      coords).fetchone() != ('home_complete',):
            raise ValueError('Complete page required for ' + code)
        proven = known_ids(db, source, config)
        shots = []
        for pos, raw, sha in db.execute("""SELECT batch_index,b.body,e.screenshot_sha FROM card_v3_batches b
              LEFT JOIN card_v3_batch_evidence e USING(request_id,plan_digest,lease_epoch,query_index,page,batch_index)
              WHERE request_id=? AND plan_digest=? AND lease_epoch=? AND query_index=? AND page=1 ORDER BY batch_index""", coords):
            if pos != len(shots) or not sha:
                raise ValueError('Missing viewport')
            shots.append(sha)
            for n, card in enumerate(json.loads(raw)):
                usable = card['product_id'] in proven and bool(evidence(card, config))
                if usable and policy['platform'] == 'mercado-libre-mx':
                    from .mercado_homepage import valid_item
                    usable = valid_item(card)
                entries.append(dict(query_index=index, sort_code=code, batch_index=pos, position=n,
                                    sha=sha, card=card, usable=usable))
        reads = db.execute('SELECT batch_index,obs_json,screenshot_sha,digest FROM shein_direct_search_reads_v1'
                           +WHERE+' AND query_index=? ORDER BY batch_index', coords).fetchall()
        if not reads:
            raise ValueError('Missing homepage evidence')
        tail, raw, sha, digest = reads[-1]
        obs = json.loads(raw)
        empty = obs.get('no_results') is True
        if (tail != len(reads)-1 or canonical_hash([obs,sha]) != digest
                or not (empty or obs.get('end') is True) or empty != (not shots)
                or (empty and (tail or obs.get('observations')))
                or shots != [s for _,body,s,_ in reads if json.loads(body).get('observations')]):
            raise ValueError('Missing or inconsistent homepage boundary')
        if len(shots) == tail:
            shots.append(sha)
        pages.append(dict(sort=code, shots=shots, empty=empty, end=sha))
    # Resolve evidence across both sorts, including cards below the configured threshold.
    parse = sales_parser(policy['platform'])
    bounds = hp.homepage_sales.bounds_for(policy['platform'], entries)

    previous = {r['identity'] for r in pool.items(db, scope)}
    limited = hp.shortlist.active(policy)
    expected, audit = [], []
    for exp in entries:
        pid = exp['card']['product_id']
        low, high = bounds.get(pid, (0, 0))
        if low > high:
            exp['usable'] = False
            reason = 'conflict'
        elif not exp['usable']:
            sold = parse(exp['card'].get('sales_text'))
            reason = ('unknown_sales' if sold is None else 'below_threshold'
                      if sold < config['min_sold'] else 'missing_or_invalid_evidence')
        elif limited:
            continue
        elif pid in previous:
            reason = 'duplicate'
        else:
            previous.add(pid)
            expected.append(pid)
            reason = 'candidate'
        if not exp['usable']:
            exp['excluded'] = reason
        if limited:
            continue
        audit.append([pid, exp['sort_code'], exp['batch_index'], exp['position'], reason])
        pool.record_exposure(db, scope, exp, fence=fence)
    if limited:
        if hp.global_pool.active(policy):
            prior = [pick for r in state.get('rounds', []) for pick in r['picks']]
            if previous != {p[0] for p in prior}:
                raise ValueError('Invalid previous term checkpoint')
            result = hp.global_pool.select_term(policy, entries, prior)
        else:
            result = hp.shortlist.select(policy, entries, previous)
        audit = result['audit']
        expected = [r[0] for r in result['picks']]
        for exp, row in zip(entries, audit, strict=True):
            exp['base_usable'] = exp['usable']
            exp['base_reason'] = exp.get('excluded')
            exp['usable'] = row[4] == 'candidate'
            if not exp['usable']:
                exp['excluded'] = row[4]
            pool.record_exposure(db, scope, exp, fence=fence)
        state.update(picks=result['picks'], shortlist_counts=result['counts'])
    state.update(expected=expected, pages=pages, audit=audit)


def commit_term(db, scope, state, config, *, fence):
    """Called inside the page transaction. A committed term has no gallery side effects."""
    index, policy = state['term'], state['policy']
    history = state.setdefault('rounds', [])
    if len(history) != index:
        raise ValueError('Unexpected pool prefix')
    seal_page(db, scope, state, config, fence)
    history.append(dict(index=index, **{k:state.pop(k) for k in
                        ('pages','audit','expected','picks','shortlist_counts')}))
    expected = [pid for r in history for pid in r['expected']]
    seen = hp.global_pool.first_seen(history)
    for row in pool.items(db,scope):
        if row['exposure']['query_index'] == index:
            pool.update_item(db,scope,dict(row,first_seen=seen[row['identity']]))
    reason = hp.global_pool.pool_stop(len(expected), len(history), policy['term_count'], limit=policy['shortlist']['limit'])
    if reason:
        state.update(expected=expected, reason=reason, pages=history[-1]['pages'],
                     pool_digest=hp.global_pool.digest(policy, history, reason))
    else:
        state.update(term=index+1, phase='search')
        db.execute('INSERT OR IGNORE INTO shein_search_rounds VALUES (?,?,?,?,0)', (*scope,index+1))
    pool.put(db, scope, state)
    pool.guard(fence)
    return state


def next_page_step(db, scope, state, terms, config, fence):
    index = state['term']
    policy = state['policy']
    shared = hp.global_pool.active(policy)
    if shared:
        if state.get('expired_frozen') or any(expired_pages(db, scope, state)):
            return dict(stage='paused', query_index=index,
                        reason='homepage_pool_expired' if state.get('pool_digest') else 'homepage_evidence_expired')
        if len(terms) != policy['term_count']:
            raise ValueError('Search terms changed')
        if 'pool_digest' not in state:
            commit_term(db, scope, state, config, fence=fence)
            if state['term'] != index:
                if state['elapsed'] >= policy['soft'] + state.get('extension', 0):
                    return dict(stage='paused', reason='ranked_budget_exhausted', query_index=index+1)
                return dict(stage='search', query_index=index+1)
        if not state['expected']:
            return dict(stage='paused', reason='homepage_no_candidates', query_index=index)
        if state['pool_digest'] != hp.global_pool.digest(policy, state['rounds'], state['reason']):
            raise ValueError('Invalid sealed pool')
        rows = pool.items(db, scope)
    else:
        if 'expected' not in state:
            seal_page(db, scope, state, config, fence)
        rows = [r for r in pool.items(db, scope) if r['exposure']['query_index'] == index]
    if hp.global_pool.text_sales(policy) and not state.get('frozen'):
        if state['elapsed'] >= policy['soft'] + state.get('extension', 0):
            return dict(stage='paused',reason='ranked_budget_exhausted',query_index=index)
        picks = {p[0]:p for r in state['rounds'] for p in r['picks']}
        for row in rows:
            pick = picks[row['identity']]
            sold = row['metrics']['sold_lower_bound']
            row['score'] = hp.global_pool.local_ranking(policy['profile'],pick[5],sold,pick[7])
            if row['score']['total'] != pick[8] or 'ordinal' in row:
                raise ValueError('Changed card ranking or existing queued decision')
        pool.enqueue(db, scope, rows, config)
        pool.guard(fence)
    stage = decide(state, rows)
    step = dict(stage=stage, query_index=index)
    if stage == 'visual_batch':
        active = [r for r in rows if 'ordinal' in r and 'score' not in r and not r.get('unavailable')]
        if not active:
            pending = [r for r in rows if 'ordinal' not in r]
            active = sorted(pending, key=lambda r:state['expected'].index(r['identity']) if shared
                            else r['first_seen'])[:policy['batch']]
            pool.enqueue(db, scope, active, config)
        step['pending'] = len(active)
    elif stage == 'paused':
        step['reason'] = 'ranked_budget_exhausted'
    else:
        if shared and not state.get('frozen'):
            state.update(hp.global_pool.rank(rows), frozen=True)
            state['manifest'] = canonical_hash([policy, state['rounds'], state['order']])
        if not state.get('frozen'):
            ordered = hp.ordered_ids(rows)
            history = state.setdefault('rounds', [])
            if len(history) != index:
                raise ValueError('Unexpected term sequence')
            history.append(dict(index=index, pages=state['pages'], audit=state['audit'],
                                expected=state['expected'], order=ordered))
            if 'picks' in state:
                history[-1].update(picks=state['picks'], shortlist_counts=state['shortlist_counts'])
            state.setdefault('order', []).extend(ordered)
            if 'picks' in state and index + 1 == len(terms):
                state['reserve_ids'] = hp.final_reserve_ids(pool.items(db,scope))
                state['order'].extend(state['reserve_ids'])
            state.update(frozen=True, reason='terms_exhausted' if index+1 == len(terms) else 'homepage_exhausted')
            state['manifest'] = canonical_hash([policy, history, state['order']])
        step.update(end_reason=state['reason'], final=shared or index+1 == len(terms))
    state['phase'] = 'gallery' if stage == 'round_end' else stage
    pool.put(db, scope, state)
    pool.guard(fence)
    return step


def verdict(row):
    if hp.global_pool.text_sales(row.get('score')):
        card = row['exposure']['card']
        return dict(first_seen=row['first_seen'], sold=row['score']['sold'], title=card['title'],
                    page_position=row['score']['page_position'], card=hp.card_digest(card))
    decision = row.get('decision')
    if decision:
        return dict(features=decision['features'], level=decision['level'],
                              photo=row['photo_sha256'], first_seen=row['first_seen'],
                              sold=row['metrics']['sold_lower_bound'])
    elif row.get('unavailable'):
        return dict(unavailable=row['unavailable'])
    else:
        raise ValueError('Unfinished candidate')


def decorate_result(db, key, state, result):
    policy = state['policy']
    if not state.get('frozen') or state['manifest'] != canonical_hash([policy,state['rounds'],state['order']]):
        raise ValueError('Unsealed homepage selection')
    rows = {row['identity']:row for row in pool.items(db,key)}
    passed = {r['item_id']:r for r in result['candidates']}
    candidates = []
    decisions = {pid:verdict(row) for pid,row in rows.items()}
    for rank,pid in enumerate(state['order'],1):
        row = rows[pid]
        exposure = row['exposure']
        item = passed[pid]
        item.update(ranking=row['score'], original_rank=rank, first_seen=row['first_seen'],
                    sort_code=exposure['sort_code'], query_index=exposure['query_index'],
                    screenshot_sha=exposure['sha'],
                    review_lower_bound=row['metrics']['review_lower_bound'])
        if not hp.global_pool.text_sales(policy):
            item['photo_sha256'] = row['photo_sha256']
        if pid in state.get('reserve_ids', []):
            item['admission'] = 'reserve'
        candidates.append(item)
    manifest = {k:policy[k] for k in ('version','company','task','snapshot','k','terms','profile','platform',
                                      'source','sha','min_sold','sorts')}
    if hp.global_pool.active(policy):
        if 'selection_mode' in policy:
            manifest['selection_mode'] = policy['selection_mode']
        manifest.update(batch=policy['batch'], threshold=policy['threshold'],
                        pool_digest=state['pool_digest'], stop_reason=state['reason'],
                        score_digest=canonical_hash([state['pool_digest'],decisions]))
    if policy.get('proof_version') == 2:
        manifest['proof_version'] = 2
    if hp.shortlist.active(policy):
        manifest.update(shortlist=policy['shortlist'], admission=policy['admission'],
                        term_count=policy['term_count'], reserve_ids=state.get('reserve_ids', []))
        proof = archive_pages(db, key, state)
        state = dict(state, rounds=[dict(r, cards_digest=canonical_hash(g))
                                    for r,g in zip(state['rounds'],proof,strict=True)])
    manifest.update(rounds=state['rounds'], decisions=decisions, order=[hp.entry(i) for i in candidates])
    result.update(ranking_manifest=dict(manifest,digest=canonical_hash(manifest)),candidates=candidates,
                  status='complete' if len(candidates)>=policy['k'] else 'partial' if candidates else 'empty')
    if result['status']=='complete':
        result.pop('reason',None)
    else:
        result['reason']=state['reason']


def archive_pages(db, key, saved):
    """Reconstruct the page sequence from direct reads and the immutable exposure ledger."""
    from .ranked_rounds import child
    rows = {r['identity']:r for r in pool.items(db,key)}
    proof = []
    for idx in range(len(saved['rounds'])):
        group = []
        proof.append(group)
        for code in saved['policy']['sorts']:
            source = key if code == 'default' else child(key,code)
            batches = []
            exposures = {(i,j):pool.checked((body,digest)) for i,j,body,digest in db.execute(
                'SELECT batch,pos,body,digest FROM ranked_exposures WHERE pool=? AND term=? AND sort=?',
                (saved['pool'],idx,code))}
            reads = db.execute('SELECT batch_index,obs_json,screenshot_sha,digest FROM shein_direct_search_reads_v1'
                               +WHERE+' AND query_index=? ORDER BY batch_index', (*source,idx)).fetchall()
            query = None
            for pos,raw,sha,digest in reads:
                obs = json.loads(raw)
                query = query or obs['search_query']
                if (pos != len(batches) or query != obs['search_query'] or canonical_hash([obs,sha]) != digest
                        or bool(obs.get('no_results') or obs.get('end')) != (pos == len(reads)-1)):
                    raise ValueError('Invalid archived page')
                cards = []
                for j, card in enumerate(obs['observations']):
                    exp = exposures.pop((pos,j))
                    pid = card['product_id']
                    if exp['sha'] != sha or exp['card']['product_id'] != pid:
                        raise ValueError('Exposure differs from original page')
                    digest = None
                    if exp['usable']:
                        row = rows[pid]
                        reason = 'candidate' if row['exposure']==exp else 'duplicate'
                        if reason == 'candidate':
                            if row.get('unavailable') and len(row.get('failed_reads',[]))!=2:
                                raise ValueError('Missing thumbnail attempts')
                            digest = canonical_hash(verdict(row))
                    else:
                        reason = exp['excluded']
                    fields = [pid,reason,digest]
                    if 'shortlist' in saved['policy']:
                        values = [card.get(k) for k in ('title','is_ad','sales_text')]
                        if values != [exp['card'].get(k) for k in ('title','is_ad','sales_text')]:
                            raise ValueError('Shortlist exposure changed')
                        fields.extend([*values, exp['base_reason']])
                    cards.append(fields)
                batches.append([sha,cards])
            if not batches or exposures:
                raise ValueError('Page proof is incomplete')
            group.append(dict(sort=code,query=query,batches=batches,empty=obs.get('no_results') is True))
    return proof


def expired_pages(db, key, state):
    from .ranked_rounds import child
    for code in state['policy']['sorts']:
        scope = key if code == 'default' else child(key,code)
        for idx, in db.execute('SELECT DISTINCT query_index FROM shein_direct_search_reads_v1'+WHERE+
                " AND (julianday(observed_at) IS NULL OR julianday(observed_at)<=julianday('now','-1 day'))", scope):
            yield idx, code, scope


def rewind_expired(db, key, state, fence):
    stale = list(expired_pages(db,key,state))
    if not stale:
        return
    pool.guard(fence)
    if state.get('pool_digest'):
        state['expired_frozen'] = True
        pool.put(db,key,state)
        return
    first = min(i for i,_,_ in stale)
    current = state['pool']
    archived = canonical_hash([current,list(key),first,'expired'])
    for idx, code, scope in stale:
        for table in ('card_v3_batches','card_v3_batch_evidence','card_v3_pages','card_v3_page_evidence',
                      'shein_direct_search_reads_v1','shein_term_runs'):
            db.execute('DELETE FROM '+table+WHERE+' AND query_index=?',(*scope,idx))
        if code != 'default':
            for table in ('ranked_rounds','ranked_packets'):
                db.execute('UPDATE '+table+' SET pool=? WHERE pool=? AND term=? AND sort=?',
                           (archived,current,idx,code))
    db.execute('UPDATE ranked_exposures SET pool=? WHERE pool=? AND term>=?',(archived,current,first))
    db.execute("UPDATE ranked_items SET pool=? WHERE pool=? AND json_extract(body,'$.exposure.query_index')>=?",
               (archived,current,first))
    db.execute('DELETE FROM shein_search_rounds'+WHERE+' AND query_index>?',(*key,first))
    state.update(term=first, rounds=state.get('rounds',[])[:first], phase='search')
    state.setdefault('expired',[]).append(archived)
    for field in ('active_sort','started'):
        state.pop(field,None)
    pool.put(db,key,state)
    pool.guard(fence)


def retire_expired(db,key,photo_scope,*,fence):
    """On an authorized new lease discard only the copied, unsubmitted stale suffix."""
    from .ranked_rounds import child
    state = pool.state(db,key)
    if hp.global_pool.active(state['policy']):
        return rewind_expired(db,key,state,fence)
    idx = state['term']
    scopes = [key if code=='default' else child(key,code) for code in state['policy']['sorts']]
    if not any(db.execute('SELECT 1 FROM shein_direct_search_reads_v1'+WHERE+
                          " AND query_index=? AND julianday(observed_at)<=julianday('now','-1 day')",
                          (*scope,idx)).fetchone() for scope in scopes):
        return
    pool.guard(fence)
    for scope in scopes:
        for table in ('card_v3_batches','card_v3_batch_evidence','card_v3_pages','card_v3_page_evidence',
                      'shein_direct_search_reads_v1','shein_term_runs'):
            db.execute('DELETE FROM '+table+WHERE+' AND query_index=?',(*scope,idx))
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='shein_round_ready'").fetchone():
        db.execute('DELETE FROM shein_round_ready'+WHERE+' AND query_index=?',(*key,idx))
    rows = pool.items(db,key)
    start = sum('ordinal' in r for r in rows if r['exposure']['query_index']<idx)
    visual = sum('ordinal' in r and not r.get('unavailable') for r in rows if r['exposure']['query_index']<idx)
    for table in ('card_v3_queue','card_v3_details','card_v3_detail_observations','card_v3_visual','card_v3_visual_evidence'):
        db.execute('DELETE FROM '+table+WHERE+' AND ordinal>=?',(*key,visual if 'visual' in table else start))
    for table in ('visual_photos','visual_verdicts'):
        if db.execute('SELECT 1 FROM sqlite_master WHERE name=?',(table,)).fetchone():
            db.execute('DELETE FROM '+table+' WHERE scope=? AND ordinal>=?',(photo_scope,visual))
    # Keep the old request and its immutable ledger available for audit.
    archived = canonical_hash([state['pool'],list(key),idx,'expired'])
    for table in ('ranked_exposures','ranked_rounds','ranked_packets'):
        if db.execute('SELECT 1 FROM sqlite_master WHERE name=?',(table,)).fetchone():
            db.execute('UPDATE '+table+' SET pool=? WHERE pool=? AND term=?',(archived,state['pool'],idx))
    db.execute("UPDATE ranked_items SET pool=? WHERE pool=? AND json_extract(body,'$.exposure.query_index')=?",
               (archived,state['pool'],idx))
    for name in ('expected','pages','audit','picks','shortlist_counts','reserve_ids','reason','manifest','frozen','active_sort','started'):
        state.pop(name,None)
    state['rounds'] = state.get('rounds',[])[:idx]
    state.update(order=[pid for r in state['rounds'] for pid in r['order']],phase='search')
    state.setdefault('expired',[]).append(archived)
    pool.put(db,key,state)
    pool.guard(fence)

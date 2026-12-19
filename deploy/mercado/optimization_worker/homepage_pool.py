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
        if not shots:
            raise ValueError('Missing homepage evidence')
        pages.append(dict(sort=code, shots=shots))
    # Resolve evidence across both sorts, including cards below the configured threshold.
    parse = sales_parser(policy['platform'])
    bounds = {}
    for exp in entries:
        card = exp['card']
        label = card.get('sales_text')
        sold = parse(label)
        if sold is not None:
            pid = card['product_id']
            lo, hi = bounds.get(pid, (0, float('inf')))
            if '+' not in label and 'k' not in label.lower():
                hi = min(hi, sold)
            bounds[pid] = max(lo, sold), hi
    if policy['platform'] == 'mercado-libre-mx':
        from .card_only import mercado_sales_label
        from .card_sales_v3 import resolve_sales
        labels = {}
        for exp in entries:
            card = exp['card']
            labels.setdefault(card['product_id'], []).append(mercado_sales_label(card.get('sales_text')))
        bounds = {pid:(1,0) if resolve_sales(values)['status'] == 'conflict' else (0,0)
                  for pid,values in labels.items()}
    previous = {r['identity'] for r in pool.items(db, scope)}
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
        elif pid in previous:
            reason = 'duplicate'
        else:
            previous.add(pid)
            expected.append(pid)
            reason = 'candidate'
        audit.append([pid, exp['sort_code'], exp['batch_index'], exp['position'], reason])
        pool.record_exposure(db, scope, exp, fence=fence)
    state.update(expected=expected, pages=pages, audit=audit)


def next_page_step(db, scope, state, terms, config, fence):
    index = state['term']
    policy = state['policy']
    if 'expected' not in state:
        seal_page(db, scope, state, config, fence)
    rows = [r for r in pool.items(db, scope) if r['exposure']['query_index'] == index]
    stage = decide(state, rows)
    step = dict(stage=stage, query_index=index)
    if stage == 'visual_batch':
        active = [r for r in rows if 'ordinal' in r and 'score' not in r and not r.get('unavailable')]
        if not active:
            active = sorted((r for r in rows if 'ordinal' not in r), key=lambda r:r['first_seen'])[:policy['batch']]
            pool.enqueue(db, scope, active, config)
        step['pending'] = len(active)
    elif stage == 'paused':
        step['reason'] = 'ranked_budget_exhausted'
    else:
        if not state.get('frozen'):
            ordered = hp.ordered_ids(rows)
            history = state.setdefault('rounds', [])
            if len(history) != index:
                raise ValueError('Unexpected term sequence')
            history.append(dict(index=index, pages=state['pages'], audit=state['audit'],
                                expected=state['expected'], order=ordered))
            state.setdefault('order', []).extend(ordered)
            state.update(frozen=True, reason='terms_exhausted' if index+1 == len(terms) else 'homepage_exhausted')
            state['manifest'] = canonical_hash([policy, history, state['order']])
        step.update(end_reason=state['reason'], final=index+1 == len(terms))
    state['phase'] = 'gallery' if stage == 'round_end' else stage
    pool.put(db, scope, state)
    pool.guard(fence)
    return step


def decorate_result(db, key, state, result):
    policy = state['policy']
    if not state.get('frozen') or state['manifest'] != canonical_hash([policy,state['rounds'],state['order']]):
        raise ValueError('Unsealed homepage selection')
    rows = {row['identity']:row for row in pool.items(db,key)}
    passed = {r['item_id']:r for r in result['candidates']}
    candidates = []
    decisions = {}
    for pid, row in rows.items():
        decision = row.get('decision')
        if decision:
            decisions[pid] = dict(features=decision['features'], level=decision['level'],
                                  photo=row['photo_sha256'], first_seen=row['first_seen'],
                                  sold=row['metrics']['sold_lower_bound'])
        elif row.get('unavailable'):
            decisions[pid] = dict(unavailable=row['unavailable'])
        else:
            raise ValueError('Unfinished candidate')
    for rank,pid in enumerate(state['order'],1):
        row = rows[pid]
        exposure = row['exposure']
        item = passed[pid]
        item.update(ranking=row['score'], original_rank=rank, first_seen=row['first_seen'],
                    sort_code=exposure['sort_code'], query_index=exposure['query_index'],
                    photo_sha256=row['photo_sha256'], screenshot_sha=exposure['sha'],
                    review_lower_bound=row['metrics']['review_lower_bound'])
        candidates.append(item)
    manifest = {k:policy[k] for k in ('version','company','task','snapshot','k','terms','profile','platform',
                                      'source','sha','min_sold','sorts')}
    manifest.update(rounds=state['rounds'], decisions=decisions, order=[hp.entry(i) for i in candidates])
    result.update(ranking_manifest=dict(manifest,digest=canonical_hash(manifest)),candidates=candidates,
                  status='complete' if len(candidates)>=policy['k'] else 'partial' if candidates else 'empty')
    if result['status']=='complete':
        result.pop('reason',None)
    else:
        result['reason']=state['reason']

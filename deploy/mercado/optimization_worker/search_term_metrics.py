"""Read-only, lease-scoped attribution and offline review helpers."""
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from .card_only import WHERE, qualifying_metrics
from .domain import canonical_hash
from .home_collection_policy import end_reason
from .visual_candidate import VisualCandidate

_PASS = {'competitor', 'broad_competitor', 'highly_similar'}


@contextmanager
def archived_search(directory, task_id, epoch=None, *, allow_unbound_usage=False):
    """Use exactly one frozen request, never stitch together different attempts."""
    def database(name):
        path = (Path(directory) / (name + '.sqlite')).resolve()
        return closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True))

    with database('research-scoped-worker') as worker:
        sql = "SELECT record FROM runs WHERE json_extract(record,'$.claim.id')=?"
        args = [task_id]
        if epoch is not None:
            sql += " AND json_extract(record,'$.claim.lease_epoch')=?"
            args.append(epoch)
        runs = worker.execute(sql + ' ORDER BY rowid DESC LIMIT 2', args).fetchall()
        if not runs or (epoch is not None and len(runs) != 1):
            raise ValueError('Missing or ambiguous task attempt')
        run = json.loads(runs[0][0])
    request, claim = run['request_id'], run['claim']
    with database('research-scoped-host') as host:
        row = host.execute('SELECT record FROM requests WHERE id=?', (request,)).fetchone()
        if not row:
            raise ValueError('Missing host request')
        record = json.loads(row[0])
    binding = record.get('collector_plan') or {}
    if (allow_unbound_usage and not binding and record.get('request_id') == request
            and record.get('payload') == claim['payload'] and not record.get('collector_pending')
            and not record.get('completed_homepage_gallery') and not record.get('result')):
        # A pre-plan timeout can account for a launch but has no trusted gallery data.
        yield None, (request, None, claim['lease_epoch']), record, claim
        return
    digest = canonical_hash({k: v for k, v in binding.items() if k != 'digest'})
    if (binding.get('digest') != digest or binding.get('request_id') != request
            or record.get('request_id') != request or record.get('payload') != claim['payload']
            or any(binding.get(k) != claim[k] for k in ('company_id', 'snapshot_id', 'input_hash'))):
        raise ValueError('Mismatched research plan')
    with database('collector-bindings') as db:
        db.execute('BEGIN')
        yield db, (request, digest, claim['lease_epoch']), record, claim


def term_report(db, scope: tuple, selection: dict, config: dict, imported: set[str]) -> list[dict]:
    queries = dict(db.execute('SELECT query_index,query FROM card_v3_queries' + WHERE, scope))
    if not queries:
        raise ValueError('Missing search evidence')
    pages = dict(db.execute('SELECT query_index,status FROM card_v3_pages' + WHERE + ' AND page=1', scope))
    attempted = set()
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shein_term_runs'").fetchone():
        attempted = {i for i, in db.execute('SELECT DISTINCT query_index FROM shein_term_runs' + WHERE, scope)}
    first, numeric = {}, set()
    for index, raw in db.execute('SELECT query_index,body FROM card_v3_batches' + WHERE
                                 + ' ORDER BY query_index,page,batch_index', scope):
        for card in json.loads(raw):
            pid = card['product_id']
            first.setdefault(pid, index)
            if qualifying_metrics(card, config):
                numeric.add(pid)
    visual = {pid: json.loads(body)['level'] for pid, body in db.execute(
        'SELECT product_id,body FROM card_v3_visual' + WHERE, scope)}
    evidence = {e['identity']: e for (raw,) in db.execute(
        'SELECT body FROM card_v3_visual_evidence' + WHERE, scope) if (e := json.loads(raw))}
    category = selection.get('profile', {}).get('category_code')
    reason = end_reason(db, scope)
    tiers = selection.get('search_tiers') or selection.get('queries', [])
    rows = []
    for i in sorted(set(queries) | set(range(len(tiers)))):
        term = tiers[i] if i < len(tiers) else {}
        audit = term.get('audit', {})
        ids = {pid for pid, index in first.items() if index == i}
        reviewed = ids & visual.keys()
        decisions = Counter(visual[pid] for pid in reviewed)
        observations = [evidence[pid] for pid in reviewed if pid in evidence]
        matches = sum('structure' in e['result']['matches'] for e in observations)
        unknown = Counter(k for e in observations for k in e['result']['unknown'])
        state = ('completed' if pages.get(i) == 'home_complete' else
                 'interrupted' if i in attempted or i in pages or ids else 'not_run')
        rows.append(dict(index=i, query=queries.get(i, term.get('text')), planned=term.get('text'),
                         actual=queries.get(i) if state != 'not_run' else None, execution=state,
                         origin=audit.get('origin', term.get('source')), slot=audit.get('slot', term.get('text')),
                         keyword_indices=audit.get('keyword_indices', []), new=len(ids), numeric=len(ids & numeric),
                         reviewed=len(reviewed), category_match=sum(e['candidate']['category'] == category
                                                                   for e in observations),
                         structure_match=matches, structure_rate=matches / len(reviewed) if reviewed else None,
                         pending_review=decisions['review'], reject=decisions['reject'],
                         visual_pass=sum(decisions[k] for k in _PASS), imported=len(ids & imported),
                         unknown_counts=dict(unknown), end_reason=reason, sample_ids=sample_ids(reviewed)))
    return rows


def sample_ids(product_ids: set[str], limit: int = 10) -> list[str]:
    return sorted(product_ids, key=lambda pid: sha256(pid.encode()).digest())[:limit]


def photo_refs(db, scope, record, claim, directory):
    binding = record['collector_plan']
    plan = binding['plan']
    source = Path(record['images'][plan['source_artifact_id']])
    if sha256(source.read_bytes()).hexdigest() != plan['viewed_source_sha256']:
        raise ValueError('Reference image changed')
    key = VisualCandidate(None, scope, plan, binding['collection_config'], claim).scope
    paths = {}
    for pid, name, digest in db.execute("""
            SELECT v.product_id,p.file,p.sha FROM card_v3_visual v
            JOIN visual_photos p ON p.ordinal=v.ordinal AND p.scope=? AND p.photo=1
            WHERE v.request_id=? AND v.plan_digest=? AND v.lease_epoch=?""", (key, *scope)):
        path = Path(directory) / 'research-scoped-host-files' / Path(name).name
        if path.is_file() and sha256(path.read_bytes()).hexdigest() == digest:
            paths[pid] = str(path)
    return str(source), paths


def blind_samples(rows, reference, photos):
    samples = []
    for row in rows:
        if row['execution'] != 'completed':
            continue
        for pid in row['sample_ids']:
            if not photos.get(pid):
                raise ValueError('Missing saved first image')
            samples.append(dict(sample=canonical_hash([reference, pid]), reference=reference,
                                candidate=photos[pid], label=''))
    return sorted(samples, key=lambda s: s['sample'])


def summarize_labels(rows):
    """Estimate total same-style items using each page's sampling fraction."""
    hits, total = 0, 0
    for row in rows:
        labels = row['labels']
        if not row['reviewed'] and not labels:
            continue
        if not labels or set(labels) - {'same', 'different', 'unknown'}:
            raise ValueError('Incomplete blind review')
        total += row['reviewed']
        hits += row['reviewed'] * labels.count('same') / len(labels)
    return dict(rate=hits / total if total else None, per_page=hits / len(rows) if rows else None)


def recommend_order(rows: list[dict]) -> list[str]:
    """Return an advisory ordering of comparable expansion slots only."""
    if len({(r['platform'], r['category'], r['visual_version']) for r in rows}) != 1:
        return []
    groups = defaultdict(list)
    for r in rows:
        if (r['index'] >= 3 and r['slot'] != 'dress' and r['execution'] == 'completed'
                and (r['labels'] or not r['reviewed'])):
            groups[r['slot']].append(r)
    ranked = []
    for slot, group in groups.items():
        if len({r['product'] for r in group if r['labels']}) < 3 or sum(r['reviewed'] for r in group) < 30:
            continue
        score = summarize_labels(group)
        ranked.append((-score['rate'], -score['per_page'], min(r['index'] for r in group), slot))
    return [r[-1] for r in sorted(ranked)] if len(ranked) >= 2 else []


def apply_labels(rows, reference, samples):
    labels = {s['sample']: s['label'] for s in samples}
    if len(labels) != len(samples) or set(labels.values()) - {'same', 'different', 'unknown'}:
        raise ValueError('Invalid or duplicate review labels')
    for row in rows:
        keys = [canonical_hash([reference, pid]) for pid in row['sample_ids']]
        row['labels'] = []
        if row['execution'] == 'completed':
            if any(key not in labels for key in keys):
                raise ValueError('Missing review labels')
            row['labels'] = [labels[key] for key in keys]


def ranked_metrics(db, scope, imported):
    """Attribute unique gains to the first eligible exposure, not every impression."""
    from .ranked_pool import state,items,checked
    saved=state(db,scope)
    by_id={r['identity']:r for r in items(db,scope)}
    groups={}
    if saved['policy']['sorts']!=['default']:
        for index,code,status,elapsed in db.execute('SELECT term,sort,status,elapsed FROM ranked_rounds WHERE pool=?',(saved['pool'],)):
            groups[index,code]=dict(status=status,elapsed=elapsed,ids=set(),exposures=0)
    for row in db.execute('SELECT body,digest FROM ranked_exposures WHERE pool=? ORDER BY rowid',(saved['pool'],)):
        exp=checked(row)
        group=groups.setdefault((exp['query_index'],exp['sort_code']),dict(status='complete',elapsed=None,ids=set(),exposures=0))
        group['exposures']+=1
        group['ids'].add(exp['card']['product_id'])
    result=[]
    for (index,code),group in groups.items():
        first=[i for i in by_id.values() if (i['exposure']['query_index'],i['exposure']['sort_code'])==(index,code)]
        result.append(dict(term=index,sort=code,status=group['status'],elapsed=group['elapsed'],exposures=group['exposures'],
            added=len(first),evaluated=sum('score' in i for i in first),
            qualified=sum(i.get('score',{}).get('eligibility')=='qualified' for i in first),
            imported=sum(i['identity'] in imported for i in first),
            overlap={c:len(group['ids']&v['ids']) for (t,c),v in groups.items() if t==index and c!=code}))
    return result


def group_progress(selection: dict, ledger: dict) -> list[dict]:
    """Exposure and qualification have different first-occurrence rules."""
    first, owners = {}, {}
    indices = range(len(selection['queries']))
    for pid, index, usable in ledger['exposures']:
        if type(index) is not int or index not in indices:
            raise ValueError('Unknown search group')
        first.setdefault(pid, index)
        if usable:
            owners.setdefault(pid, index)
    rows = []
    for group in selection['groups']:
        row = {field: group[field] for field in ('group','text','query_index','score','reason')}
        i = row['query_index']
        row.update(status='not_generated', sorts=None, new_items=None, passed=None, selected=None, imported=None)
        rows.append(row)
        if i is None:
            continue
        if i not in ledger['started'] and i not in ledger['complete'] and i not in first.values():
            row.update(status='not_run', reason='early_stop' if ledger['finished'] else None)
            continue
        row.update(status='completed' if i in ledger['complete'] else 'active',
                   sorts=ledger['sorts'].get(i,0), new_items=sum(index == i for index in first.values()))
        for field in ('passed','selected','imported'):
            if ledger.get(field) is not None:
                row[field] = sum(owners.get(pid) == i for pid in ledger[field])
    return rows


def live_groups(db, scope, selection, config, pages, ranked, finished):
    from .card_only import evidence
    complete = {i for i, done in enumerate(pages) if done}
    started, sorts = set(complete), Counter(complete)
    exposures, passed, selected = [], set(), None
    if ranked:
        from .ranked_pool import state, items, checked, rank_pool
        saved = state(db, scope)
        key = (saved['pool'],)
        if saved['policy']['sorts'] != ['default']:
            sorts.clear()
            for i, status in db.execute('SELECT term,status FROM ranked_rounds WHERE pool=?', key):
                started.add(i)
                sorts[i] += int(status == 'complete')
            if saved.get('active_sort'):
                started.add(saved['active_sort'][0])
            terminal = Counter(i for i, in db.execute('SELECT term FROM ranked_rounds WHERE pool=?', key))
            complete = {i for i,n in terminal.items() if n == len(saved['policy']['sorts']) and sorts[i]}
        for raw in db.execute('SELECT body,digest FROM ranked_exposures WHERE pool=? ORDER BY rowid', key):
            e = checked(raw)
            exposures.append((e['card']['product_id'], e['query_index'], e['usable']))
            started.add(e['query_index'])
        winners, reserve = rank_pool(items(db,scope), saved['policy']['k'])
        passed = {r['identity'] for r in winners + reserve}
        if saved.get('frozen'):
            selected = set(saved['order'][:saved['policy']['k']]) if 'pool_digest' in saved else {r['identity'] for r in winners}
            if saved.get('reserve_ids'):
                passed.update(saved['reserve_ids'])
                selected = set(saved['order'][:saved['policy']['k']])
    else:
        for i, raw in db.execute('SELECT query_index,body FROM card_v3_batches'+WHERE+
                                 ' ORDER BY query_index,page,batch_index',scope):
            started.add(i)
            for card in json.loads(raw):
                exposures.append((card['product_id'], i, bool(evidence(card,config))))
        passed = {pid for pid,raw in db.execute('SELECT product_id,body FROM card_v3_visual'+WHERE,scope)
                  if json.loads(raw)['level'] in _PASS}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shein_term_runs'").fetchone():
        started.update(i for i, in db.execute('SELECT DISTINCT query_index FROM shein_term_runs'+WHERE, scope))
    ledger = dict(exposures=exposures, passed=passed, selected=selected, started=started,
                  complete=complete, sorts=sorts, finished=finished)
    owners = {}
    for pid, i, usable in exposures:
        if usable and pid in passed:
            owners.setdefault(config['platform']+':'+pid.split(':')[-1], i)
    return dict(version=5, digest=selection['search_digest'], rows=group_progress(selection,ledger), owners=owners)


def sync_ranked_pages(progress):
    """Multi-sort batches live under child scopes, one logical page per term."""
    rows = [r for r in progress['search_groups_v5']['rows'] if r['query_index'] is not None]
    pages = [int(r['status']=='completed') for r in rows]
    progress['card_v3'].update(completed_pages=pages, selected_per_query=[r['passed'] for r in rows])
    progress['queries'] = sum(pages)

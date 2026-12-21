"""Offline paired evaluation. No writes to the collector or to Odoo."""
import argparse
import json
import math
import sqlite3
from collections import defaultdict
from pathlib import Path
from statistics import mean, median


def round_stats(db, scope, imported):
    from optimization_worker import ranked_pool as pool
    data = pool.state(db, scope)
    key = data['pool']
    ids = defaultdict(set)
    counts = defaultdict(int)
    first = defaultdict(list)
    first_seen = {}
    for body, digest in db.execute('SELECT body,digest FROM ranked_exposures WHERE pool=? ORDER BY rowid',(key,)):
        card = pool.checked((body,digest))
        coord = card['query_index'], card['sort_code']
        first_seen.setdefault(card['card']['product_id'], coord)
        ids[coord].add(card['card']['product_id'])
        counts[coord] += 1
    for row in pool.items(db, scope):
        e = row['exposure']
        first[e['query_index'],e['sort_code']].append(row)
    if data['policy']['sorts'] == ['default']:
        rounds = [(i,'default','complete',None) for i in data.get('collected',[])]
    else:
        rounds = db.execute('SELECT term,sort,status,elapsed FROM ranked_rounds WHERE pool=? ORDER BY rowid',(key,))
    records = []
    prior = defaultdict(dict)
    for term, code, status, elapsed in rounds:
        coord = term,code
        record = dict(term=term+1,sort=code,status=status,seconds=elapsed)
        records.append(record)
        if status == 'unavailable':
            continue
        rows = first[coord]
        record.update(first_exposure=sum(value==coord for value in first_seen.values()),
                      exposures=counts[coord], unique=len(ids[coord]), new=len(rows),
                      evaluated=sum('score' in i for i in rows),
                      qualified=sum(i.get('score',{}).get('eligibility')=='qualified' for i in rows),
                      imported=None if imported is None else sum(i['identity'] in imported for i in rows),
                      overlap={name:len(ids[coord]&seen) for name,seen in prior[term].items()})
        prior[term][code] = ids[coord]
    return records


def _index(rows):
    result = {}
    for row in rows:
        style = row['style']
        if not isinstance(style,str) or not style or style in result:
            raise ValueError('Unique style required')
        result[style] = None
        if row.get('executed',True) is False:
            continue
        n, k, qualified = (row[field] for field in ('selected','k','qualified'))
        hits, elapsed = row.get('hits'), row.get('elapsed')
        if (not all(type(x) is int for x in (n,k,qualified)) or k<1 or not 0<=n<=min(qualified,k)
                or hits is not None and (type(hits) is not int or not 0<=hits<=n)
                or elapsed is not None and (type(elapsed) not in (int,float) or not math.isfinite(elapsed) or elapsed<=0)):
            raise ValueError('Invalid style counts or time')
        result[style] = dict(row, precision=hits/n if n and hits is not None else None, full=n==k)
    return result


def _summary(by_style):
    rows = [r for r in by_style.values() if r is not None]
    precision = [r['precision'] for r in rows if r['precision'] is not None]
    timed = [r for r in rows if r.get('elapsed') and r.get('hits') is not None]
    times = [t for r in rows for t in r.get('seconds_per_item',[])]
    if any(type(t) not in (int,float) or not math.isfinite(t) or t<=0 for t in times):
        raise ValueError('Invalid item duration')
    return dict(executed=len(rows), zero_selected=[r['style'] for r in rows if not r['selected']],
                labelled=len(precision),macro_precision=mean(precision) if precision else None,
                full_rate=mean(r['full'] for r in rows) if rows else None,
                qualified=sum(r['qualified'] for r in rows) if rows else None,
                hits_per_minute=60*sum(r['hits'] for r in timed)/sum(r['elapsed'] for r in timed) if timed else None,
                median_seconds=median(times) if times else None)


def report_runs(baseline, trial):
    old, new = _index(baseline), _index(trial)
    styles = sorted(old.keys() | new.keys())
    by_style = {s:dict(baseline=old.get(s), trial=new.get(s)) for s in styles}
    matches = []
    paired = []
    for s in styles:
        a,b = old.get(s),new.get(s)
        if not (a and b and a.get('input_hash') and a['input_hash']==b.get('input_hash') and a['k']==b['k']):
            continue
        paired.append(s)
        left,right = a.get('eligibility',{}),b.get('eligibility',{})
        if left and left.keys()==right.keys() and all(type(x) is bool for x in [*left.values(),*right.values()]):
            matches.extend(left[i]==right[i] for i in left)
    return dict(baseline=_summary(old),trial=_summary(new),by_style=by_style,paired=paired,
                comparable=bool(styles) and len(paired)==len(styles), compared_items=len(matches),
                eligibility_agreement=mean(matches) if matches else None)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--baseline',type=Path)
    p.add_argument('--trial',type=Path)
    p.add_argument('--ledger',type=Path)
    p.add_argument('--scope',nargs=3,metavar=('REQUEST','PLAN','EPOCH'))
    p.add_argument('--imported',type=Path)
    args = p.parse_args()
    if args.ledger and args.scope:
        db = sqlite3.connect(args.ledger.resolve().as_uri()+'?mode=ro', uri=True)
        try:
            db.execute('BEGIN')
            value = round_stats(db, (*args.scope[:2],int(args.scope[2])),
                                set(json.loads(args.imported.read_text())) if args.imported else None)
        finally:
            db.close()
    elif args.baseline and args.trial:
        value = report_runs(json.loads(args.baseline.read_text()),json.loads(args.trial.read_text()))
    else:
        p.error('Supply --baseline and --trial, or --ledger and --scope')
    print(json.dumps(value,ensure_ascii=False,allow_nan=False,indent=2))


if __name__ == '__main__':
    main()

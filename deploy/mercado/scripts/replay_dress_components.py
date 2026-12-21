"""Read-only comparison of archived dress decisions, without submitting verdicts."""
import argparse
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from optimization_worker.card_only import WHERE
from optimization_worker.card_sales_v3 import assess_visual
from optimization_worker.search_term_metrics import archived_search


def _assess(source, row):
    return assess_visual(source['source'], row['candidate'], source['secondary'], row['secondary'],
                         source['style'], row['style'], strict=row.get('strict', False),
                         rules_version=row.get('rules_version'), homepage_rounds=source['homepage_rounds'])


def simulate(source, entries):
    if not entries:
        raise ValueError('No archived visual decisions')
    baseline = [_assess(source, row) for row in entries]
    mismatches = sum(result != row['result'] for result, row in zip(baseline, entries))
    primary = source['source']
    if mismatches or primary['category'] != 'dress' or primary['components'] is not None:
        return baseline, mismatches, []
    changed = deepcopy(source)
    changed['source']['components'] = dict(status='not_applicable', value=None)
    return baseline, 0, [_assess(changed, row) for row in entries]


def replay(source: dict, entries: list[dict]) -> dict:
    baseline, mismatches, changed = simulate(source, entries)
    matches = sum('structure' in r['matches'] for r in changed if r['level'] in
                  ('highly_similar', 'competitor', 'broad_competitor'))
    return dict(baseline=dict(Counter(r['level'] for r in baseline)), mismatches=mismatches,
                changed=dict(Counter(r['level'] for r in changed)) if changed else None,
                structure_exact=matches if changed else None)


def load_evidence(db, scope, record):
    binding = record['collector_plan']
    row = db.execute('SELECT body FROM card_v3_visual_source' + WHERE, scope).fetchone()
    if not row:
        raise ValueError('Missing visual source')
    source = json.loads(row[0])
    if source['source'] != binding['plan']['design_profile']['primary']:
        raise ValueError('Visual source differs from plan')
    source['homepage_rounds'] = binding['collection_config'].get('homepage_rounds', False)
    entries = [json.loads(raw) for raw, in db.execute(
        'SELECT body FROM card_v3_visual_evidence' + WHERE + ' ORDER BY ordinal', scope)]
    decisions = {pid: json.loads(raw) for pid, raw in db.execute(
        'SELECT product_id,body FROM card_v3_visual' + WHERE, scope)}
    if (len(entries) != len(decisions) or {r['identity'] for r in entries} != decisions.keys()
            or any(r['result']['level'] != decisions[r['identity']]['level'] for r in entries)):
        raise ValueError('Incomplete or inconsistent evidence')
    return source, entries


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task', required=True, type=int)
    parser.add_argument('--epoch', required=True, type=int)
    args = parser.parse_args()
    with archived_search('.local/optimization-codex-worker', args.task, args.epoch) as (db, scope, record, _):
        report = replay(*load_evidence(db, scope, record))
        print(json.dumps(report, sort_keys=True))
        if report['mismatches']:
            raise SystemExit(1)

"""Odoo shell read-only report. TASK_ID=834, optional BLIND_EXPORT=1 or BLIND_LABELS=path.json."""
import json
import os
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path('deploy/mercado').resolve()))
from optimization_worker.search_term_metrics import (
    apply_labels, archived_search, blind_samples, photo_refs, recommend_order, summarize_labels, term_report,
)


def report(task):
    directory = Path('.local/optimization-codex-worker')
    with archived_search(directory, task.id) as (db, scope, record, claim):
        binding = record['collector_plan']
        if task.company_id.id != claim['company_id'] or task.snapshot_id.id != claim['snapshot_id']:
            raise ValueError('Task scope mismatch')
        selection = record.get('suggestion_selection') or {}
        config = binding['collection_config']
        imported = {row['identity'].split(':')[-1] for row in (task.research_gallery_progress or {}).get('items', [])
                    if row.get('state') == 'imported'}
        rows = term_report(db, scope, selection, config, imported)
        summary = dict(task=task.id, state=task.state, version=selection.get('search_term_version'), queries=rows)
        if selection.get('search_term_version') == 5:
            from optimization_worker.shein_four_groups import verify_binding
            verify_binding(record,claim)
            summary['groups'] = [{field:g[field] for field in ('group','query_index','text','score','reason')}
                                 for g in selection['groups']]
        if os.getenv('BLIND_EXPORT') == '1' or os.getenv('BLIND_LABELS'):
            source, photos = photo_refs(db, scope, record, claim, directory)
            if os.getenv('BLIND_EXPORT') == '1':
                return blind_samples(rows, source, photos)
            apply_labels(rows, source, json.loads(Path(os.environ['BLIND_LABELS']).read_text()))
            plan = binding['plan']
            for row in rows:
                row.update(product=plan['viewed_source_sha256'], category=plan['category'],
                           platform=config['platform'], visual_version=plan.get('visual_rules_version', 'default'))
            summary['initial'] = summarize_labels([r for r in rows[:3] if r['execution'] == 'completed'])
        return summary


try:
    if os.getenv('REVIEW_REPORTS'):
        reports = [json.loads(Path(name).read_text()) for name in os.environ['REVIEW_REPORTS'].split(os.pathsep)]
        result = dict(recommended_slots=recommend_order([r for item in reports for r in item['queries']]))
    else:
        result = report(env['meli.optimization.task'].browse(int(os.environ['TASK_ID'])))
except (sqlite3.Error, OSError, ValueError, KeyError) as exc:
    result = dict(state='insufficient_evidence', error='证据不足或输入无效', reason=str(exc))
print(json.dumps(result, ensure_ascii=False))

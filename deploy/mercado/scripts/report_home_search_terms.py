"""Read-only report: TASK_ID=710 .venv/bin/python odoo-bin shell -c .local/odoo.conf -d mercado --no-http < deploy/mercado/scripts/report_home_search_terms.py"""
import json
import os
from pathlib import Path
import sqlite3
import sys
from contextlib import closing

sys.path.insert(0, str(Path('deploy/mercado').resolve()))
from optimization_worker.card_only import qualifying_metrics


def report(task):
    directory = Path('.local/optimization-codex-worker')

    def database(name):
        return closing(sqlite3.connect(f'file:{directory}/{name}.sqlite?mode=ro', uri=True))

    with database('research-scoped-worker') as worker:
        latest = worker.execute("""SELECT json_extract(record,'$.request_id') FROM runs
            WHERE json_extract(record,'$.claim.id')=? ORDER BY rowid DESC LIMIT 1""", (task.id,)).fetchone()
    if not latest:
        return {'state': task.state, 'queries': []}
    with database('research-scoped-host') as host:
        record = json.loads(host.execute('SELECT record FROM requests WHERE id=?', latest).fetchone()[0])
    config = dict(record['context']['snapshot']['payload']['collection_config'], homepage_rounds=True)
    selection = record.get('suggestion_selection') or {}
    category = selection.get('profile', {}).get('category_code')
    imported = {row['identity'].split(':')[-1] for row in (task.research_gallery_progress or {}).get('items', [])
                if row.get('state') == 'imported'}
    first = {}
    passed = set()
    with database('collector-bindings') as ledger:
        for index, body in ledger.execute('SELECT query_index,body FROM card_v3_batches WHERE request_id=? ORDER BY query_index,batch_index', latest):
            for card in json.loads(body):
                pid = card['product_id']
                first.setdefault(pid, index)
                if qualifying_metrics(card, config):
                    passed.add(pid)
        visual = {pid:json.loads(body)['level'] for pid,body in ledger.execute(
            'SELECT product_id,body FROM card_v3_visual WHERE request_id=?', latest)}
        matches = set()
        for body, in ledger.execute('SELECT body FROM card_v3_visual_evidence WHERE request_id=?', latest):
            evidence = json.loads(body)
            if category and evidence.get('candidate', {}).get('category') == category:
                matches.add(evidence['identity'])
        rows = []
        for index, query in ledger.execute('SELECT query_index,query FROM card_v3_queries WHERE request_id=? ORDER BY query_index', latest):
            ids = {pid for pid, source in first.items() if source == index}
            rows.append(dict(query=query, new=len(ids), numeric=len(ids & passed), reviewed=len(ids & visual.keys()),
                             category_match=len(ids & matches), imported=len(ids & imported),
                             visual_pass=sum(visual.get(pid) in ('highly_similar','competitor','broad_competitor') for pid in ids)))
    return dict(task=task.id, state=task.state, version=selection.get('search_term_version'), queries=rows)


print(json.dumps(report(env['meli.optimization.task'].browse(int(os.environ['TASK_ID']))), ensure_ascii=False))

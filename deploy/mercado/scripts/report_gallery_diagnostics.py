"""Read one scoped research attempt, including pre-instrumentation journals."""
import argparse
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3

from optimization_worker.gallery_diagnostics import usage_summary, handoff_times
from optimization_worker import ranked_pool
from optimization_worker.research_return_bridge import next_gallery_step
from optimization_worker.search_term_metrics import archived_search


def timeline(db, request):
    """Interleave structural events and failures. Timestamps are UTC, not per-call durations."""
    events = db.execute("""
        SELECT timestamp, stage, code FROM (
            SELECT timestamp, stage, code FROM invocation_telemetry WHERE request_id=? AND
               (stage IN ('browser_start','browser_end','gallery_stage','gallery_recovery','event_dropped')
                OR (stage='agent_stop_signal' AND code LIKE 'gallery_%')
                OR (stage='bridge' AND (code LIKE 'binding_status:%' OR code LIKE 'candidate_failure:%'
                     OR code LIKE 'direct_gallery_%' OR code LIKE 'page_blocked:%')))
            UNION ALL
            SELECT timestamp, 'browser_failure', error_class FROM invocation_tool_failures
                WHERE request_id=? AND server IN ('cua_repl','mcp__cua_repl','computer-use','mcp__computer_use')
        ) ORDER BY timestamp DESC LIMIT 80
    """, (request, request)).fetchall()
    return [(datetime.fromisoformat(ts).isoformat(timespec='milliseconds'), stage, code)
            for ts, stage, code in reversed(events) if re.fullmatch(r'[A-Za-z0-9_:]{1,100}',code)]


def report(directory, task, epoch=None):
    with archived_search(directory, task, epoch) as (ledger, scope, record, claim):
        pending = record.get('collector_pending') or {}
        resolved = record.get('state') == 'resolved'
        # Completion replaces collector_pending with a compact ranking and final receipts.
        result = (record if resolved else pending).get('result') or {}
        ranking = result.get('ranking_manifest') or {}
        if ranking.get('task') != task or ranking.get('snapshot') != claim['snapshot_id']:
            raise ValueError('Missing or mismatched ranking')
        current = record
        if record.get('state') == 'waiting' and record.get('resume_state') == 'candidate_images_pending':
            current = dict(record, state='candidate_images_pending')
        step = next_gallery_step(current) or {}
        identity = step.get('identity', '')
        if identity and not re.fullmatch(r'(shein-us:[0-9]+|mercado-libre-mx:MLM[0-9]+)', identity):
            raise ValueError('Invalid gallery identity')
        failures = pending.get('gallery_failures', {}).get(identity, [])
        imports = pending.get('candidate_imports', {})
        images = pending.get('gallery_manifests', {}).get(identity, {}).get('images', [])
        uploads = record.get('candidate_image_receipts', {}) if resolved else pending.get('candidate_uploads', {})
        pool = ranked_pool.state(ledger, scope)
        budget = pool['policy']['budget'] + pool.get('extension', 0)
        confirmed = (result['homepage_gallery_counts']['imported'] if resolved
                     else sum(v.get('state')=='confirmed' for v in imports.values()))
        path = (Path(directory) / 'research-scoped-dispatch.sqlite').resolve()
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)) as db:
            events = timeline(db, scope[0])
            recovered = len((record if resolved else pending).get('gallery_recoveries', {}))
            usage = usage_summary(db, scope[0], max(0, confirmed-recovered))
        reason = record.get('reason')
        return dict(task=task, epoch=claim['lease_epoch'], snapshot=claim['snapshot_id'],
                    import_attempts=imports.get(identity,{}).get('attempts',0),
                    receipt_queries=imports.get(identity,{}).get('queries',0),
                    reason=reason if reason in ('ranked_import_conflict','ranked_receipt_unknown','ranked_browser_wait','ranked_browser_retry','browser_unavailable',
                                                 'ranked_budget_exhausted','captcha_required','login_required') else None,
                    processed=ranking['decision_count'] if 'decision_count' in ranking else len(ranking['decisions']),
                    target=ranking['k'],
                    confirmed=confirmed, invocation_usage=usage,
                    confirmed_images=sum(v.get('state')=='confirmed' for v in uploads.values()),
                    pending_step=step.get('stage'), current=identity or None,
                    active_seconds_recorded=round(pool['elapsed'], 1), budget_seconds=budget,
                    current_images=len(images), current_uploaded=sum(
                        uploads.get(f'{identity}:{i}', {}).get('state') == 'confirmed' for i in range(len(images))),
                    manifest_saved=identity in pending.get('gallery_manifests', {}) if identity else None,
                    product_failures=[f['code'] for f in failures if f.get('code') in (
                        'gallery_not_available','gallery_image_failed','product_not_available','gallery_navigation_failed')],
                    operation_trace=any(stage in ('browser_start','browser_end') for _,stage,_ in events),
                    recent_events=events)


def all_epochs(directory, task):
    """Aggregate only validated attempts, never merge candidate state across them."""
    from optimization_worker.research_result_candidates import all_candidates
    def connect(name):
        path = (Path(directory)/('research-scoped-'+name+'.sqlite')).resolve()
        return closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True))

    with connect('worker') as db:
        epochs = [row[0] for row in db.execute("""SELECT json_extract(record,'$.claim.lease_epoch')
            FROM runs WHERE json_extract(record,'$.claim.id')=? ORDER BY 1""",(task,))]
    if not epochs or len(set(epochs)) != len(epochs):
        raise ValueError('Missing or duplicate epoch')
    keys, items, images, skipped = set(), set(), set(), set()
    calls, attempts = [], []
    with connect('dispatch') as db:
        db.execute('BEGIN')
        for epoch in epochs:
            with archived_search(directory,task,epoch,allow_unbound_usage=True) as (_, scope, record, claim):
                keys.add((claim['company_id'],claim['snapshot_id'],claim['input_hash']))
                if len(keys) != 1 or scope[0] in calls or claim['lease_epoch'] != epoch:
                    raise ValueError('Different task or request')
                calls.append(scope[0])
                pending = record.get('collector_pending') or record.get('completed_homepage_gallery') or {}
                if record.get('state') == 'resolved':
                    pending = record
                    confirmed = {r['platform']+':'+r['item_id'] for r in all_candidates(record['result'])
                                 if r.get('gallery_state','complete') == 'complete'}
                    if len(confirmed) != record['result']['homepage_gallery_counts']['imported']:
                        raise ValueError('Ambiguous confirmed items')
                else:
                    confirmed = {k for k,v in pending.get('candidate_imports',{}).items()
                                 if v.get('state') == 'confirmed'}
                items.update(confirmed)
                uploads = pending.get('candidate_uploads') or pending.get('candidate_image_receipts',{})
                images.update(k for k,v in uploads.items() if v.get('state')=='confirmed')
                skipped.update(v['identity'] for v in pending.get('gallery_skips',[]))
                usage = usage_summary(db,scope[0],0)
                attempts.append(dict(epoch=epoch,plan_bound=bool(scope[1]),confirmed=len(confirmed),usage=usage,
                                     intervals_ms=handoff_times(db,scope[0]) if usage else {}))
        return dict(task=task, epochs=attempts, confirmed=len(items), confirmed_images=len(images),
                    skipped=len(skipped), invocation_usage=usage_summary(db,calls,len(items)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('task',type=int)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument('--epoch',type=int)
    scope.add_argument('--all-epochs',action='store_true')
    parser.add_argument('--directory',type=Path,default=Path('.local/optimization-codex-worker'))
    args = parser.parse_args()
    try:
        result = all_epochs(args.directory,args.task) if args.all_epochs else report(args.directory,args.task,args.epoch)
        print(json.dumps(result,ensure_ascii=False))
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError):
        parser.exit(1, 'Missing, invalid or mismatched task records.\n')

"""Read-only by default. Approved local operator handoff for a parked gallery."""
import argparse
import base64
from configparser import ConfigParser
from contextlib import closing, nullcontext
from datetime import datetime, timezone, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

from optimization_worker import db_target, frozen_gallery as fg, ranked_pool
from optimization_worker.domain import canonical_hash, homepage_selection as hp
from optimization_worker.candidate_image_upload import prepare_candidate_import
from optimization_worker.research_return_bridge import next_gallery_step
from _meli_optimization_worker_domain_v1 import media_store


def require(ok, message):
    if not ok:
        raise ValueError(message)


def rejected(intent):
    require(intent.get('state')=='unknown' and intent.get('attempts',0)>0
            and intent.get('reason')=='gallery_conflict','ambiguous_post')


def status(elapsed,limit,approved):
    return 'ready' if elapsed<limit or approved else 'wait_budget'


def execute(report,data,expected,apply):
    if not expected or report['status']=='already_done':
        return report
    require(report['status']=='ready' and report.get('plan_digest')==expected
            and canonical_hash(data)==expected,'stale_or_blocked')
    return apply(data,expected)


def readonly(path):
    return closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True))


def binary(cur,root,company,aid,digest,encoded):
    if encoded:
        return base64.b64decode(bytes(encoded),validate=True)
    # No LRU touches, pending-file updates or cache population during preview.
    obj = media_store.linked(cur,aid,company,digest)
    require(obj,'missing_object_link')
    cache = root/'.local/image-storage/cache'/str(company)/digest
    if cache.is_file():
        return media_store.checked(cache.read_bytes(),digest)
    return media_store.checked(subprocess.check_output(
        [str(root/'.local/cos-venv/bin/python'),str(root/'deploy/mercado/scripts/cos/fetch.py'),obj[0],digest],
        timeout=35,stderr=subprocess.DEVNULL),digest)


class Preview:
    def __init__(self,record):
        self.record=record

    def _db(self):
        return nullcontext()

    def _get(self,db,request):
        return dict(self.record,retired=False,state='candidate_images_pending')


def inspect_task(cur,root,task,snapshot,approved=False,expected=None):
    from optimization_worker.research_upload import intent_id
    cur.execute("""SELECT state,lease_epoch,company_id,case_id,payload,status_detail,research_archived,
                          lease_expires_at FROM meli_optimization_task
                    WHERE id=%s AND snapshot_id=%s AND scoped_research AND task_type='research.bestseller'""",(task,snapshot))
    row=cur.fetchone()
    require(row,'missing_task')
    state,epoch,company,case,payload,detail,archived,expires=row
    cur.execute("""SELECT id,kind,payload,receipt,digest,worker_uid,create_date FROM meli_optimization_event
                    WHERE task_id=%s AND company_id=%s ORDER BY id""",(task,company))
    events=cur.fetchall()
    if archived or state in ('succeeded','cancelled','canceled') or any(
            kind=='ranked_reconciliation' and digest==expected for _,kind,_,_,digest,_,_ in events):
        return dict(status='already_done',task=task,state=state),{}
    require((state=='running' and expires and expires<datetime.now(timezone.utc).replace(tzinfo=None))
            or (state=='waiting' and (detail or {}).get('code')=='ranked_import_conflict'),'owner_active_or_wrong_state')
    cur.execute("""SELECT request_id,state FROM meli_optimization_external_request
                   WHERE task_id=%s AND NOT retry_superseded AND state IN ('unknown','dispatched')""",(task,))
    active=cur.fetchall()
    require(len(active)==1 and active[0][1]=='unknown','ambiguous_request')
    rid=active[0][0]
    base=root/'.local/optimization-codex-worker'
    with readonly(base/'research-scoped-worker.sqlite') as worker, readonly(base/'research-scoped-host.sqlite') as host, readonly(base/'collector-bindings.sqlite') as ledger:
        runs=[json.loads(r[0]) for r in worker.execute(
            "SELECT record FROM runs WHERE json_extract(record,'$.claim.id')=? ORDER BY json_extract(record,'$.claim.lease_epoch')",(task,))]
        selected=[]
        for run in runs:
            claim=run['claim']
            if claim['snapshot_id']!=snapshot or claim['company_id']!=company:
                raise ValueError('scope_changed')
            raw=host.execute('SELECT record FROM requests WHERE id=?',(run['request_id'],)).fetchone()
            if not raw or not fg.ready(record:=json.loads(raw[0])):
                continue
            plan=record['collector_plan']
            require(claim['input_hash']==plan['input_hash']==canonical_hash(payload)
                    and plan['case_id']==case and plan['snapshot_id']==snapshot and plan['company_id']==company,
                    'input_changed')
            require(not run.get('pending') and not run.get('recovery_pending')
                    and (run.get('done') or state=='running' and record['request_id']==rid),'run_in_flight')
            key=(record['request_id'],plan['digest'],claim['lease_epoch'])
            pool=ranked_pool.state(ledger,key)
            require(pool['policy']==plan['ranked_policy'] and pool.get('phase')=='gallery','pool_changed')
            fg.describe(record)
            selected.append((record,claim,pool))
    require(len(selected)==2,'expected_two_rankings')
    (first,c1,s1),(last,c2,s2)=selected
    require(last['request_id']==rid and c2['lease_epoch']==epoch,'request_changed')
    first_desc=fg.describe(first)
    a=first['collector_pending']
    b=last['collector_pending']
    manifest=a['result']['ranking_manifest']
    history=[]
    artifacts={}
    receipts={}
    registered={}
    now=datetime.now(timezone.utc).replace(tzinfo=None)
    for _,kind,data,receipt,digest,uid,created in events:
        if kind=='scoped_request_registration':
            registered[data['request_id']]=(data['initial_epoch'],uid)
        if kind=='research_artifact':
            require(registered[data['request_id']][1]==uid,'foreign_artifact')
            artifacts[data['request_id'],data['intent_id']]=receipt
        if kind in ('candidate_import','homepage_failure'):
            source=data['source'] if kind=='homepage_failure' else data['result']['evidence'][0]['source']
            require(source==first_desc['source'] and canonical_hash(data)==digest
                    and uid==registered[first['request_id']][1],'conflicting_business_event')
            history.append((kind,data))
            if kind=='candidate_import':
                require(receipt==a['candidate_imports'][data['identity']]['receipt']
                        and digest==receipt['payload_hash'],'changed_receipt')
                receipts[receipt['library_id']]=data['result']['candidates'][0]
    require(registered[rid]==(epoch,registered[first['request_id']][1])
            and registered[first['request_id']][0]==c1['lease_epoch'],'owner_changed')
    cp=fg.replay(manifest,history)
    current=cp['next']
    cur.execute("""SELECT id,gallery_state,payload,company_id,case_id,snapshot_id FROM meli_optimization_library
                   WHERE task_id=%s ORDER BY id""",(task,))
    libraries=cur.fetchall()
    require([r[0] for r in libraries]==list(receipts) and all(
        r[1]=='complete' and r[2]['research_candidate']==receipts[r[0]] and r[3:]==(company,case,snapshot)
        for r in libraries),'library_changed')
    intent=b['candidate_imports'][current]
    rejected(intent)
    prior=prepare_candidate_import(Preview(last),rid,c2,current,lambda:None)
    require(canonical_hash(prior)==intent['digest'],'intent_changed')
    for record in (first,last):
        pending=record['collector_pending']
        m=pending['result']['ranking_manifest']
        proofs=pending['data']['v3_observations']['homepage_proof']
        require(hp.valid_manifest(m,company,task,snapshot,manifest['k']) and hp.check_proof(
                m,proofs,terms=record['collector_plan']['plan']['queries']),'ranking_invalid')
    require(not hp.valid_slot(b['result']['ranking_manifest'],cp['confirmed'],[],current,registered=cp['failures']),
            'unexplained_conflict')
    cp.update(source=first_desc['source'],reconciled_request=rid,reconciled_digest=intent['digest'])
    pending,proofs=fg.compose(first,[first,last],cp)
    merged=dict(first,collector_pending=pending,state='candidate_images_pending',retired=False)
    step=next_gallery_step(merged)
    require(step['stage']=='import' and step['identity']==current,'unexpected_next_step')
    next_payload=prepare_candidate_import(Preview(merged),first['request_id'],c1,current,lambda:None)
    evidence=intent_id('evidence','')
    all_proofs=list(proofs.items())+[(evidence,dict(owner=rid,artifact_id=b['artifact_id'],digest=b['digest']))]
    for key,proof in all_proofs:
        aid=int(proof['artifact_id'])
        digest=proof['digest']
        receipt=artifacts[proof['owner'],key]
        require(receipt['artifact_id']==aid and receipt['digest']==digest,'artifact_receipt_changed')
        cur.execute('SELECT data,create_date FROM meli_optimization_artifact WHERE id=%s AND company_id=%s AND case_id=%s AND digest=%s',
                    (aid,company,case,digest))
        encoded,created=cur.fetchone()
        require(created>=now-timedelta(hours=24),'expired_artifact')
        require(hashlib.sha256(binary(cur,root,company,aid,digest,encoded)).hexdigest()==digest,'invalid_binary')
    for upload in pending['candidate_uploads'].values():
        path=Path(upload['image_path']).resolve()
        require(path.is_relative_to(base.resolve()) and hashlib.sha256(path.read_bytes()).hexdigest()==upload['digest'],
                'local_file_changed')
    limit=s1['policy']['budget']
    budget=fg.inherited_budget([s1,s2],limit)
    total=limit+budget['extension']
    elapsed=budget['elapsed']
    grant=300 if approved and elapsed>=total else 0
    data=dict(task=task,snapshot=snapshot,company=company,state=state,epoch=epoch,request=rid,
              input_hash=canonical_hash(payload),proposal=first_desc,prior=fg.describe(last),
              events=[[e[0],e[1],e[4]] for e in events],intent=intent,proofs=proofs,
              next=current,payload_digest=canonical_hash(next_payload),grant=grant,budget=budget)
    return dict(task=task,snapshot=snapshot,epoch=epoch,state=state,status=status(elapsed,total,approved),
                source_epoch=c1['lease_epoch'],source_artifact=a['artifact_id'],ranked=len(manifest['order']),
                decisions=len(manifest['decisions']),confirmed=list(receipts),target=manifest['k'],
                skipped=[s['identity'] for s in cp['skips']],next=current,action=step['stage'],
                verified_images=len(pending['candidate_uploads']),reuse=len(next_payload['images']),
                attempts=intent['attempts'],elapsed=round(elapsed),allowed=total,grant=grant,
                plan_digest=canonical_hash(data)),data


def run(root,task,snapshot,grant,expected):
    cfg=ConfigParser(interpolation=None)
    config_path=root/'.local/odoo.conf'
    cfg.read(config_path)
    options=cfg['options']
    require(db_target.expected_identity(options)==db_target.CLOUD,'wrong_environment')
    with closing(db_target.connect_checked(options)) as conn:
        conn.autocommit=False
        conn.set_session(readonly=True,isolation_level='REPEATABLE READ')
        with conn.cursor() as cur:
            cur.execute('SHOW transaction_read_only')
            require(cur.fetchone()==('on',),'preview_not_readonly')
            report,data=inspect_task(cur,root,task,snapshot,grant,expected)
    def apply(values,digest):
        require(root==Path(__file__).resolve().parents[3] and values['state']=='waiting','deployed_parked_task_required')
        sys.path.insert(0,str(root))
        import odoo
        from odoo.modules.registry import Registry
        from odoo.tools import config
        config.parse_config(['-c',str(config_path),'-d','mercado','--no-http','--max-cron-threads=0'])
        with Registry('mercado').cursor() as cr:
            db_target.check_cursor(cr,options)
            env=odoo.api.Environment(cr,odoo.SUPERUSER_ID,{'allowed_company_ids':[values['company']]})
            return env['meli.optimization.task'].browse(task)._authorize_ranked_reconciliation(values,digest)
    return execute(report,data,expected,apply)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--runtime-root',required=True,type=Path)
    parser.add_argument('--task',required=True,type=int)
    parser.add_argument('--snapshot',required=True,type=int)
    parser.add_argument('--grant-five-minutes',action='store_true')
    parser.add_argument('--expect-digest')
    group=parser.add_mutually_exclusive_group()
    group.add_argument('--apply',action='store_true')
    group.add_argument('--dry-run',action='store_true')
    args=parser.parse_args()
    if args.apply!=bool(args.expect_digest):
        parser.error('--apply requires --expect-digest')
    try:
        print(json.dumps(run(args.runtime_root.resolve(),args.task,args.snapshot,args.grant_five_minutes,args.expect_digest)))
    except Exception as exc:
        import traceback
        where=traceback.extract_tb(exc.__traceback__)[-1]
        print(json.dumps(dict(status='blocked',error=type(exc).__name__,location=f'{Path(where.filename).name}:{where.lineno}')))
        raise SystemExit(1)


if __name__=='__main__':
    main()

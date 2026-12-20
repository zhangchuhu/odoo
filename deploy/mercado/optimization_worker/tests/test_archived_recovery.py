import tempfile, unittest, hashlib, base64, json
from unittest.mock import patch

EVIDENCE=b'{}'
DIGEST=hashlib.sha256(EVIDENCE).hexdigest()
from pathlib import Path
from optimization_worker.journal import Journal
from optimization_worker.archived_recovery import recover_archived


class ScopedGalleryTest(unittest.TestCase):
    def test_repeated_readable_observations_do_not_change_resume_checkpoint(self):
        from optimization_worker.archived_recovery import captcha_resume_marker
        with tempfile.TemporaryDirectory() as directory:
            ledger=Path(directory)/'ledger'
            import sqlite3
            with sqlite3.connect(ledger) as db:
                db.execute('CREATE TABLE verification_watch_diagnostics (event_id INTEGER,code TEXT,source TEXT)')
                db.execute("INSERT INTO verification_watch_diagnostics VALUES (1,'page_cleared','extension')")
                db.execute("INSERT INTO verification_watch_diagnostics VALUES (2,'page_cleared','extension')")
                db.execute("INSERT INTO verification_watch_diagnostics VALUES (3,'page_blocked','extension')")
            claim={'company_id':2,'id':42,'snapshot_id':3}
            self.assertEqual(captcha_resume_marker(ledger,claim,{'event_id':1}),captcha_resume_marker(ledger,claim,{'event_id':2}))
            self.assertNotEqual(captcha_resume_marker(ledger,claim,{'event_id':2}),captcha_resume_marker(ledger,claim,{'event_id':3}))
    def test_captcha_clearance_must_match_current_gallery_and_lease(self):
        import sqlite3
        from optimization_worker.archived_recovery import gallery_captcha_ready
        from optimization_worker.home_verification_watch import initialize,arm,observe
        with tempfile.TemporaryDirectory() as directory:
            ledger=Path(directory)/'collector-bindings.sqlite'
            claim=dict(company_id=2,id=42,snapshot_id=3,lease_epoch=4)
            binding=dict(tab_id=7,window_id=8,session_id='a'*32)
            scope=(2,42,3,4)
            with sqlite3.connect(ledger) as db:
                initialize(db)
                arm(db,'request',scope,'detail',{'product_id':'123','platform':'shein-us'},binding,fence=lambda:True)
                observe(db,'request',scope,binding,{'url':'https://us.shein.com/test-p-123.html','product_id':'123','blocked':False},authorize=lambda:True)
            self.assertFalse(gallery_captcha_ready(ledger,'request',claim,'shein-us:123'))
            self.assertFalse(gallery_captcha_ready(ledger,'request',claim,'shein-us:456'))
            self.assertFalse(gallery_captcha_ready(ledger,'request',dict(claim,lease_epoch=5),'shein-us:123'))
    def test_staged_gallery_recovery_revalidates_sealed_queries_and_saved_reason(self):
        from optimization_worker.archived_recovery import _revalidate_staged_result
        from unittest.mock import Mock
        plan={'collector_id':'rec','request_id':'r','digest':'digest','plan':{'platform':'mercado-libre-mx',
              'queries':['a','b','c'],'category':'dress'}}
        data={'queries':[{'query':q} for q in ['a','b','c','d']]}
        result={'reason':'time_budget_exhausted'}
        ledger=Mock()
        ledger.sealed_queries.return_value=['d']
        ledger.budget_elapsed.return_value=3601
        with patch('optimization_worker.collector_import.convert_staged_evidence',return_value={'reason':'time_budget_exhausted'}) as convert:
            _revalidate_staged_result(ledger,plan,{'lease_epoch':3},data,result,'2026-01-01T00:00:00Z',
                                      {'result_limit':10,'min_sold':500,'min_reviews':50,'min_rating':4.1})
            self.assertEqual(convert.call_args.args[4],['d'])
            ledger.sealed_queries.return_value=['other']
            with self.assertRaises(ValueError):
                _revalidate_staged_result(ledger,plan,{'lease_epoch':3},data,result,'2026-01-01T00:00:00Z',
                                          {'result_limit':10,'min_sold':500,'min_reviews':50,'min_rating':4.1})

    def test_waiting_original_resumes_same_epoch_and_only_once_per_gallery_step(self):
        self._check_waiting_original('page_unreadable')

    def test_direct_browser_wait_requires_live_probe_and_retries_step_once(self):
        self._check_waiting_original('browser_unavailable')

    def test_ranked_browser_retry_keeps_one_automatic_attempt_per_step(self):
        self._check_waiting_original('ranked_browser_retry')

    def test_ranked_browser_repeat_waits_for_authorized_reattachment(self):
        self._check_waiting_original('ranked_browser_wait')

    def test_verified_captcha_continues_original_gallery(self):
        self._check_waiting_original('captcha_required')

    def test_shein_wait_replays_one_intent_and_suppresses_same_step_after_restart(self):
        self._check_waiting_original('captcha_required', shein=True)

    def test_ranked_resume_on_both_platforms(self):
        for platform in ('shein-us', 'mercado-libre-mx'):
            for reason in ('ranked_browser_retry', 'ranked_browser_wait'):
                with self.subTest(platform=platform, reason=reason):
                    self._check_waiting_original(reason, browser_platform=platform)

    def _check_waiting_original(self, reason, shein=False, browser_platform=None):
        from optimization_worker.archived_recovery import resume_waiting_gallery
        from optimization_worker.domain import canonical_hash
        from optimization_worker.host_session import SessionStore
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            j=Journal(root/'worker','worker-identity')
            self.addCleanup(lambda: j.close())
            store=SessionStore(root/'host','worker-identity')
            claim=dict(id=240,company_id=1,snapshot_id=256,task_type='research.bestseller',
                       input_hash='hash',payload={},lease_epoch=5,lease_token='original')
            ctx={'snapshot':{'case_id':251}}
            platform = browser_platform or ('shein-us' if shein else 'mercado-libre-mx')
            strategy = 'shein-home-v1' if platform == 'shein-us' else 'card-home-v4'
            if reason in ('browser_unavailable','ranked_browser_retry','ranked_browser_wait'):
                ctx['snapshot']['payload']={'collection_mode':'card-only-v1','collection_config':{
                    'platform':platform,'strategy':strategy}}
            request='original-request'
            plan=dict(request_id=request,company_id=1,snapshot_id=256,input_hash='hash',case_id=251,
                      collector_id='rec',plan={'platform':platform,'queries':['a','b','c'],'category':'dress'},
                      collection_config={'result_limit':5,'min_sold':100,'min_reviews':0,'min_rating':0})
            if browser_platform:
                plan['plan']['strategy'] = strategy
                plan['collection_config'].update(platform=platform, strategy=strategy)
                plan['ranked_policy'] = {'platform': platform}
            plan['digest']=canonical_hash(plan)
            can={'item_id':'MLM1','platform':'mercado-libre-mx','url':'https://articulo.mercadolibre.com.mx/MLM-1'}
            if platform == 'shein-us':
                can={'item_id':'123','platform':'shein-us','url':'https://us.shein.com/x-p-123.html'}
            result={'status':'complete','evidence':[{'observed_at':'2026-01-01T00:00:00Z','source':'odoo-artifact:1611:sha256:'+DIGEST}],
                    'candidates':[can]}
            host=dict(request_id=request,context=ctx,payload={},task_type=claim['task_type'],collector_plan=plan,
                      binding=canonical_hash({'kind':claim['task_type'],'payload':{},'context':ctx}),
                      state='waiting',reason=reason,resume_state='candidate_images_pending',retired=True,
                      retirement_reason='original_worker_lease_inactive',collector_artifact_id='1611',collector_evidence={},
                      collector_pending={'ledger_v1':True,'artifact_id':'1611','digest':DIGEST,'data':{},'result':result})
            confirmed = {}
            if browser_platform:
                from optimization_worker.research_upload import intent_id
                identity = platform + ':' + can['item_id']
                key = identity + ':0'
                source = 'https://example.test/one'
                result['ranking_manifest'] = {'k': 1, 'order': [identity]}
                can['images'] = [dict(order=0, source=source, artifact_id='901', sha256=DIGEST)]
                host['collector_pending'].update(
                    gallery_manifests={identity: {'detail_url': can['url'], 'images': [source, 'https://example.test/two']}},
                    candidate_uploads={key: dict(order=0, source=source, artifact_id='901', digest=DIGEST,
                                                 state='confirmed', ledger_v1=True)})
                confirmed[intent_id('image', key)] = {'artifact_id': '901', 'digest': DIGEST}
            with store._db() as db: store._put(db,host)
            j.save(dict(claim=claim,context=ctx,request_id=request,phase='calling',sequence=3,done=True,outcome='waiting'))
            if reason=='captcha_required':
                import sqlite3
                from optimization_worker.home_verification_watch import initialize,arm,observe
                scope=(1,240,256,5);browser={'tab_id':7,'window_id':8,'session_id':'a'*32}
                from optimization_worker.home_resume_policy import shein_gallery_checkpoint
                from optimization_worker.research_return_bridge import next_gallery_step
                def authorize_gallery():
                    with sqlite3.connect(root/'collector-bindings.sqlite') as db:
                        initialize(db)
                        expected={'product_id':can['item_id']}
                        page={'url':can['url'],'product_id':can['item_id'],'blocked':False}
                        if shein:
                            step=next_gallery_step(dict(host,state='candidate_images_pending'))
                            checkpoint=shein_gallery_checkpoint(host,step)
                            expected.update(platform='shein-us',checkpoint=checkpoint)
                            page['gallery']={'version':1,'checkpoint':checkpoint,'area':'viewer','width':800,'height':900}
                        arm(db,request,scope,'gallery' if shein else 'detail',expected,browser,fence=lambda:True)
                        observe(db,request,scope,browser,page,authorize=lambda:True)
                if not shein:
                    authorize_gallery()
                from optimization_worker.research_return_bridge import next_gallery_step
                previous=canonical_hash(['1611',DIGEST,{},next_gallery_step(dict(host,state='candidate_images_pending'))])
                import json
                saved=json.loads(j.db.execute('SELECT record FROM runs').fetchone()[0])
                saved['gallery_resume_checkpoint']=previous
                j.save(saved)
            client=Mock(research_ledger_enabled=True)
            client.artifact.return_value={'data':base64.b64encode(EVIDENCE).decode(),'digest':DIGEST,'mime_type':'application/json','case_id':251,'company_id':1}
            client.continue_registered_research.return_value={'request_id':request,'claim':dict(claim,lease_token='rotated')}
            dispatcher=Mock()
            # The archived card evidence predates all gallery uploads. Simulate the
            # original homepage reader while keeping the real receipt checks.
            original = dict(result, candidates=[{k: v for k, v in can.items() if k != 'images'}])
            reader = ('optimization_worker.visual_v3_finalize.build_result' if browser_platform
                      else 'optimization_worker.archived_recovery.convert_evidence')
            with patch(reader, return_value=original), patch(
                    'optimization_worker.visual_v3_finalize.snapshot_evidence', return_value={}):
                self.assertFalse(resume_waiting_gallery(j,store,client,dispatcher,241))
                if shein:
                    from optimization_worker.client import APIError
                    for _ in range(3):
                        self.assertFalse(resume_waiting_gallery(j,store,client,dispatcher,240))
                    client.continue_registered_research.assert_not_called()
                    authorize_gallery()
                    success=client.continue_registered_research.return_value
                    client.continue_registered_research.side_effect=[APIError(503),success]
                    self.assertFalse(resume_waiting_gallery(j,store,client,dispatcher,240))
                    client.continue_registered_research.assert_called_once()
                    j.close()
                    j=Journal(root/'worker','worker-identity')
                    saved=json.loads(j.db.execute('SELECT record FROM runs').fetchone()[0])
                    saved['gallery_retry_after']=0
                    j.save(saved)
                options={}
                if reason in ('browser_unavailable','ranked_browser_retry','ranked_browser_wait'):
                    self.assertFalse(resume_waiting_gallery(j,store,client,dispatcher,240))
                    self.assertFalse(resume_waiting_gallery(j,store,client,dispatcher,240,browser_ready=lambda:False))
                    client.continue_registered_research.assert_not_called()
                    self.assertEqual(dispatcher.gallery_diagnostic.call_args.args[2], 'probe_failed')
                    options['browser_ready']=lambda:True
                self.assertTrue(resume_waiting_gallery(j,store,client,dispatcher,240,**options))
                if reason in ('browser_unavailable','ranked_browser_retry','ranked_browser_wait'):
                    self.assertEqual(dispatcher.gallery_diagnostic.call_args.args[2], 'reattached')
                row=j.active()[0]
                self.assertEqual((row['request_id'],row['phase'],row['claim']['lease_epoch'],row['claim']['lease_token']),
                                 (request,'host_pending',5,'rotated'))
                self.assertEqual(store.inspect(request)['state'],'candidate_images_pending')
                dispatcher.acknowledge_reconciliation.assert_called_once_with(request, gallery_retry=True)
                expected={'evidence_artifact_id':'1611','evidence_digest':DIGEST,'confirmed_images':confirmed}
                if browser_platform:
                    from optimization_worker.research_return_bridge import next_gallery_step
                    restored = store.inspect(request)
                    self.assertEqual(row['claim']['snapshot_id'], 256)
                    self.assertEqual(restored['context'], ctx)
                    self.assertEqual(restored['collector_plan'], plan)
                    self.assertEqual(restored['collector_pending'], host['collector_pending'])
                    self.assertEqual(next_gallery_step(restored)['order'], 1)
                if reason=='captcha_required':expected['captcha_verified']=True
                if reason in ('browser_unavailable','ranked_browser_retry','ranked_browser_wait'):expected['browser_verified']=True
                self.assertEqual(client.continue_registered_research.call_args.kwargs,expected)
                row.update(phase='calling',done=True,outcome='waiting')
                j.save(row)
                with store._db() as db: store._put(db,host)
                if reason=='ranked_browser_wait':
                    # The server rejects an unchanged checkpoint until the user requests resume.
                    from optimization_worker.client import APIError
                    client.continue_registered_research.side_effect=APIError(400)
                    self.assertFalse(resume_waiting_gallery(j,store,client,dispatcher,**options))
                    self.assertEqual(dispatcher.gallery_diagnostic.call_args.args[2], 'resume_http_400')
                    self.assertEqual(client.continue_registered_research.call_count,2)
                    self.assertFalse(resume_waiting_gallery(j,store,client,dispatcher,**options))
                    self.assertEqual(client.continue_registered_research.call_count,2)
                    return
                if shein:
                    authorize_gallery()
                self.assertFalse(resume_waiting_gallery(j,store,client,dispatcher,**options))
                if shein:
                    self.assertEqual(client.continue_registered_research.call_count,2)
                    self.assertEqual(client.continue_registered_research.call_args_list[0],client.continue_registered_research.call_args_list[1])
                    with sqlite3.connect(root/'collector-bindings.sqlite') as db:
                        self.assertEqual(db.execute("SELECT count(*) FROM verification_watch_diagnostics WHERE code='gallery_resume_duplicate'").fetchone()[0],1)
                else:
                    client.continue_registered_research.assert_called_once()
                client.recover_lease.assert_not_called()

    def test_confirmed_image_proof_excludes_unknown_or_mismatched_upload(self):
        from optimization_worker.archived_recovery import _confirmed_images
        from optimization_worker.research_upload import intent_id
        image={'order':0,'artifact_id':'901','source':'https://example.test/one','sha256':DIGEST}
        candidate={'platform':'mercado-libre-mx','item_id':'MLM1','url':'https://example.test/detail','images':[image]}
        identity='mercado-libre-mx:MLM1'
        key=identity+':0'
        pending={'result':{'candidates':[candidate]},'gallery_manifests':{identity:{'detail_url':candidate['url'],'images':[image['source']]}},
                 'candidate_uploads':{key:{'order':0,'ledger_v1':True,'state':'confirmed','artifact_id':'901','digest':DIGEST,'source':image['source']}}}
        self.assertEqual(_confirmed_images(pending),{intent_id('image',key):{'artifact_id':'901','digest':DIGEST}})
        pending['candidate_uploads'][key]['state']='unknown'
        with self.assertRaises(ValueError): _confirmed_images(pending)
        pending['candidate_uploads'][key]['state']='confirmed'
        image['artifact_id']='999'
        with self.assertRaises(ValueError): _confirmed_images(pending)

@patch("optimization_worker.archived_recovery.convert_evidence", return_value={"status":"complete","candidates":[{"item_id":"MLM1"}]})
class RecoveryTest(unittest.TestCase):
    def test_gallery_recovery_allows_pending_candidate_import_to_reconcile(self, mock_convert):
        from optimization_worker.archived_recovery import _recoverable_gallery_step
        self.assertTrue(_recoverable_gallery_step({'stage':'import'}))
        self.assertTrue(_recoverable_gallery_step({'stage':'reconcile_import'}))
        self.assertFalse(_recoverable_gallery_step({'stage':'reconcile_image'}))
    def test_waiting_unknown_after_foreign_worker_can_recover_same_gallery(self, mock_convert):
        class Client:
            identity='fixture';timeout=1
            def recover_lease(self, claim, request, intent):return {**claim,'lease_epoch':claim['lease_epoch']+1,'lease_token':'new'}
            def heartbeat(self, claim):return claim
            def artifact(self, artifact_id):return {'digest':DIGEST,'case_id':3,'company_id':1,'mime_type':'application/json','data':base64.b64encode(EVIDENCE).decode()}
        class Store:
            def __init__(self):self.row={'request_id':'request','task_type':'research.bestseller','retired':True,'retirement_reason':'original_worker_lease_inactive','state':'candidate_images_pending','payload':{},'collector_plan':{'request_id':'request','input_hash':'hash','company_id':1,'case_id':3,'snapshot_id':2,'collector_id':'rec','plan':{'platform':'mercado-libre-mx','queries':['a','b','c'],'category':'dress'},'collection_config':{'result_limit':1,'min_sold':0,'min_reviews':0,'min_rating':0}},'collector_pending':{'artifact_id':334,'digest':DIGEST,'data':{},'result':{'status':'complete','evidence':[{'observed_at':'2026-01-01T00:00:00Z'}],'candidates':[{'item_id':'MLM1'}]}}}
            def inspect(self,request):return dict(self.row)
            def reactivate_research(self,request,claim,*,validate_only=False):
                if not validate_only:self.row['retired']=False
        with tempfile.TemporaryDirectory() as tmp:
            c=Client();s=Store();j=Journal(Path(tmp)/'worker.sqlite',c.identity)
            claim={'id':60,'task_type':'research.bestseller','input_hash':'hash','snapshot_id':2,'company_id':1,'payload':{},'lease_epoch':5,'lease_token':'old','heartbeat_seconds':30}
            j.save({'claim':claim,'request_id':'request','phase':'calling','sequence':3,'done':True,'outcome':'waiting'})
            recover_archived(j,s,c,'request',service_lock=Path(tmp)/'service.lock')
            self.assertEqual(j.active()[0]['phase'],'host_pending');self.assertFalse(s.row['retired']);j.close()

    def test_interrupted_reactivation_reuses_recovered_lease(self, mock_convert):
        class Client:
            identity='fixture';timeout=1
            def __init__(self): self.calls=0
            def recover_lease(self, old, request, intent):
                self.calls+=1;return {**old,'lease_epoch':2,'lease_token':'new'}
            def heartbeat(self, claim):return claim
            def artifact(self, artifact_id):return {'digest':DIGEST,'case_id':3,'company_id':1,'mime_type':'application/json','data':base64.b64encode(EVIDENCE).decode()}
        class Store:
            def __init__(self):self.fail=True;self.row={'request_id':'request','task_type':'research.bestseller','retired':True,'retirement_reason':'original_worker_lease_inactive','state':'candidate_images_pending','payload':{},'collector_plan':{'request_id':'request','input_hash':'hash','company_id':1,'case_id':3,'snapshot_id':2,'collector_id':'rec','plan':{'platform':'mercado-libre-mx','queries':['a','b','c'],'category':'dress'},'collection_config':{'result_limit':1,'min_sold':0,'min_reviews':0,'min_rating':0}},'collector_pending':{'artifact_id':334,'digest':DIGEST,'data':{},'result':{'status':'complete','evidence':[{'observed_at':'2026-01-01T00:00:00Z'}],'candidates':[{'item_id':'MLM1'}]}}}
            def inspect(self,request):return dict(self.row)
            def reactivate_research(self,request,claim,*,validate_only=False):
                if not validate_only and self.fail:self.fail=False;raise RuntimeError('crash')
                if not validate_only:self.row['retired']=False
        with tempfile.TemporaryDirectory() as tmp:
            c=Client();s=Store();j=Journal(Path(tmp)/'worker.sqlite',c.identity)
            claim={'id':60,'task_type':'research.bestseller','input_hash':'hash','snapshot_id':2,'company_id':1,'payload':{},'lease_epoch':1,'lease_token':'old','heartbeat_seconds':30}
            j.save({'claim':claim,'request_id':'request','phase':'host_pending','sequence':2,'done':True,'outcome':'lease_lost'})
            with self.assertRaises(RuntimeError):recover_archived(j,s,c,'request',service_lock=Path(tmp)/'service.lock')
            self.assertTrue(j.active()[0]['recovery_pending'])
            recover_archived(j,s,c,'request',service_lock=Path(tmp)/'service.lock')
            self.assertEqual(c.calls,1);self.assertFalse(j.active()[0].get('recovery_pending',False));j.close()

    def test_incomplete_reactivation_cannot_dispatch_or_upload(self, mock_convert):
        from optimization_worker.host_session import fence
        class Client:
            def heartbeat(self, claim):raise AssertionError('pending recovery must not be dispatched')
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'worker.sqlite';j=Journal(path,'fixture')
            j.save({'claim':{'id':60,'input_hash':'h','lease_epoch':2},'request_id':'r','recovery_pending':True});j.close()
            with self.assertRaises(ValueError): fence(Client(),path,'r')

    def test_session_checkpoint_preserves_unknown_image_for_reconciliation(self, mock_convert):
        from optimization_worker.host_session import SessionStore
        from optimization_worker.domain import canonical_hash
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','fixture')
            claim={'task_type':'research.bestseller','company_id':1,'snapshot_id':2,'input_hash':'h','payload':{}}
            plan={'request_id':'request','company_id':1,'snapshot_id':2,'input_hash':'h','case_id':3}
            plan['digest']=canonical_hash(plan)
            row={'request_id':'request','task_type':'research.bestseller','payload':{},'state':'candidate_images_pending',
                 'retired':True,'retirement_reason':'original_worker_lease_inactive',
                 'context':{'snapshot':{'case_id':3}},'collector_plan':plan,
                 'collector_pending':{'artifact_id':'334','candidate_uploads':{'MLM1:0':{'state':'invalid'}}}}
            with store._db() as db:store._put(db,row)
            with self.assertRaises(ValueError):store.reactivate_research('request',claim)
            self.assertTrue(store.inspect('request')['retired'])
            row['collector_pending']['candidate_uploads']['MLM1:0']['state']='unknown'
            with store._db() as db:store._put(db,row)
            store.reactivate_research('request',claim,validate_only=True)
            self.assertTrue(store.inspect('request')['retired'])
            store.reactivate_research('request',claim)
            self.assertFalse(store.inspect('request').get('retired',False))
            self.assertEqual(store.inspect('request')['collector_pending']['candidate_uploads']['MLM1:0']['state'],'unknown')

    def test_service_lock_prevents_parallel_recovery(self, mock_convert):
        import fcntl, os
        with tempfile.TemporaryDirectory() as tmp:
            lock=Path(tmp)/'service.lock'; fd=os.open(lock,os.O_CREAT|os.O_RDWR,0o600)
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            j=Journal(Path(tmp)/'worker.sqlite','fixture')
            try:
                with self.assertRaises(BlockingIOError): recover_archived(j,None,None,'request',service_lock=lock)
            finally:
                j.close();os.close(fd)

    def test_preserves_request_and_unretires_only_after_renewal(self, mock_convert):
        class Client:
            identity='fixture'; timeout=1
            def recover_lease(self, old, request, intent):
                assert request=='request';return {**old,'lease_epoch':2,'lease_token':'new'}
            def heartbeat(self, claim): assert claim['lease_token']=='new';return claim
            def artifact(self, artifact_id): return {'digest':DIGEST,'case_id':3,'company_id':1,'mime_type':'application/json','data':base64.b64encode(EVIDENCE).decode()}
        class Store:
            def __init__(self):self.row={'request_id':'request','task_type':'research.bestseller','retired':True,'retirement_reason':'original_worker_lease_inactive','state':'candidate_images_pending','payload':{},'context':{'snapshot':{'snapshot_id':2,'case_id':3,'company_id':1}},'collector_plan':{'request_id':'request','input_hash':'hash','company_id':1,'case_id':3,'snapshot_id':2,'collector_id':'rec','plan':{'platform':'mercado-libre-mx','queries':['a','b','c'],'category':'dress'},'collection_config':{'result_limit':1,'min_sold':0,'min_reviews':0,'min_rating':0}},'collector_pending':{'artifact_id':334,'digest':DIGEST,'data':{},'result':{'status':'complete','evidence':[{'observed_at':'2026-01-01T00:00:00Z'}],'candidates':[{'item_id':'MLM1'}]}}}
            def inspect(self,request):return dict(self.row)
            def reactivate_research(self,request,claim,*,validate_only=False):
                if not validate_only:self.row['retired']=False
        with tempfile.TemporaryDirectory() as tmp:
            c=Client();s=Store();j=Journal(Path(tmp)/'worker.sqlite',c.identity)
            claim={'id':60,'task_type':'research.bestseller','input_hash':'hash','snapshot_id':2,'company_id':1,'payload':{},'lease_epoch':1,'lease_token':'old','heartbeat_seconds':30}
            j.save({'claim':claim,'request_id':'request','phase':'host_pending','sequence':2,'done':True,'outcome':'lease_lost'})
            recover_archived(j,s,c,'request',service_lock=Path(tmp)/'service.lock')
            active=j.active();self.assertEqual(len(active),1);self.assertEqual(active[0]['request_id'],'request');self.assertEqual(active[0]['claim']['lease_epoch'],2);self.assertEqual(active[0]['sequence'],2);self.assertFalse(s.row['retired']);j.close()

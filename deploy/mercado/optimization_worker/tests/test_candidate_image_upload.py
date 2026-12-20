import base64
import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from PIL import Image
from optimization_worker.host_session import SessionStore, SessionProvider, SessionPending
from optimization_worker import candidate_image_upload as upload
from optimization_worker.domain import canonical_hash


def png(color):
    stream=io.BytesIO(); Image.new('RGB',(3,4),color).save(stream,format='PNG'); return stream.getvalue()


class CandidateUploadTest(unittest.TestCase):
    def test_v2_candidate_import_accepts_verified_receipt_and_reconciles(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','test')
            with store._db() as db:store._put(db,{'request_id':'r','state':'candidate_images_pending','collector_pending':{}})
            proof={'version':'gallery_evidence_v2','value':'fixture'};payload={'identity':'shein-us:1','gallery_evidence':proof}
            receipt={'identity':'shein-us:1','library_id':42,'gallery_evidence_sha256':canonical_hash(proof),'payload_hash':canonical_hash(payload)}
            class Client:
                def import_research_candidate(self,*args):return receipt
            with patch('optimization_worker.candidate_image_upload.prepare_candidate_import',return_value=payload):
                self.assertEqual(upload.import_candidate(store,'r',{},'shein-us:1',Client(),lambda:None),receipt)
                self.assertEqual(upload.import_candidate(store,'r',{},'shein-us:1',Client(),lambda:None),receipt)
    def test_deferred_conflict_and_uncertain_receipt_advance_the_queue(self):
        from unittest.mock import Mock, patch
        from optimization_worker.client import APIError
        from optimization_worker.research_return_bridge import next_gallery_step, gallery_progress
        for outcome, reason in [(APIError(409), 'gallery_conflict'), (TimeoutError(), 'receipt_unknown'),
                                (APIError(0), 'receipt_unknown'), ({}, 'receipt_unknown')]:
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as tmp:
                store = SessionStore(Path(tmp)/'host.sqlite','test')
                rows = [dict(platform='shein-us',item_id=i,url='url'+i) for i in ('1','2')]
                first, second = 'shein-us:1', 'shein-us:2'
                plan = {'request_id':'r'}
                plan['digest'] = canonical_hash(plan)
                pending = dict(candidate_import_v1=True,result=dict(candidates=rows),
                               gallery_manifests={first:{'images':['a']}},
                               candidate_uploads={first+':0':{'state':'confirmed'}})
                with store._db() as db:
                    store._put(db,dict(request_id='r',state='candidate_images_pending',collector_plan=plan,
                                       collector_pending=pending))
                client = Mock(spec=['research_candidate_import_status','import_research_candidate'])
                client.research_candidate_import_status.return_value = None
                if isinstance(outcome,Exception):
                    client.import_research_candidate.side_effect = outcome
                else:
                    client.import_research_candidate.return_value = outcome
                with patch.object(upload,'prepare_candidate_import',return_value={'identity':first}):
                    for _ in range(2):
                        upload.import_candidate(store,'r',{},first,client,lambda:None)
                record = store.inspect('r')
                self.assertEqual(next_gallery_step(record)['identity'],second)
                progress = gallery_progress(record)
                self.assertEqual(progress['items'][0], dict(identity=first,state='deferred',library_id=None,reason=reason))
                with store._db() as db:
                    record = store._get(db,'r')
                    record['collector_pending']['gallery_skips'] = [dict(identity=second,reason='operator_requested')]
                    store._put(db,record)
                self.assertEqual(upload.finish(store,'r',{},lambda:None),0)
                finished = store.inspect('r')
                self.assertEqual(finished['result']['gallery_deferred'],[dict(identity=first,reason=reason,attempts=2)])
                self.assertIn(first,finished['deferred_gallery_evidence']['candidate_imports'])

    def test_global_import_outage_does_not_consume_candidate_budget(self):
        from unittest.mock import Mock, patch
        from optimization_worker.client import APIError
        for post_status, read_status in [(503, None), (409, 409), (0, 503), (408, 409)]:
            with self.subTest(post_status=post_status), tempfile.TemporaryDirectory() as tmp:
                store = SessionStore(Path(tmp)/'host.sqlite','test')
                with store._db() as db:
                    store._put(db,dict(request_id='r',state='candidate_images_pending',collector_pending={}))
                client = Mock(spec=['research_candidate_import_status','import_research_candidate'])
                client.import_research_candidate.side_effect = APIError(post_status)
                if read_status:
                    client.research_candidate_import_status.side_effect = APIError(read_status)
                with patch.object(upload,'prepare_candidate_import',return_value={'identity':'shein-us:1'}):
                    with self.assertRaises(APIError):
                        upload.import_candidate(store,'r',{},'shein-us:1',client,lambda:None)
                intent = store.inspect('r')['collector_pending']['candidate_imports']['shein-us:1']
                self.assertEqual(intent['state'],'unknown')
                self.assertNotIn('attempts',intent)

    def test_prepare_candidate_import_without_screenshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','test')
            plan={'request_id':'r','company_id':2,'case_id':3,'snapshot_id':4,'input_hash':'h'};plan['digest']=canonical_hash(plan)
            source='https://img.ltwebstatic.com/a.webp';digest='a'*64
            image={'artifact_id':'11','source':source,'order':0,'sha256':digest}
            candidate={'platform':'shein-us','item_id':'1','url':'https://us.shein.com/a-p-1.html','images':[image],'gallery_image_urls':[source]}
            evidence={'version':'gallery_evidence_v2','platform':'shein-us','identity':'shein-us:1','variant':'grey',
                      'photos':[{'order':0,'thumbnail':'https://img.ltwebstatic.com/a_thumbnail_220x293.webp','source':source}]}
            pending={'ledger_v1':True,'artifact_id':'10','digest':'d','result':{'schema_version':'1','evidence':[{'id':'e'}],'status':'complete','candidates':[candidate]},
                     'gallery_manifests':{'shein-us:1':{'detail_url':candidate['url'],'images':[source],'gallery_evidence':evidence,'evidence_sha256':canonical_hash(evidence)}},
                     'candidate_uploads':{'shein-us:1:0':{'state':'confirmed','ledger_v1':True,'artifact_id':'11','digest':digest,'source':source,'order':0}}}
            with store._db() as db:store._put(db,{'request_id':'r','state':'candidate_images_pending','collector_plan':plan,'collector_pending':pending})
            payload=upload.prepare_candidate_import(store,'r',{'company_id':2,'snapshot_id':4,'input_hash':'h'},'shein-us:1',lambda:None)
            self.assertEqual(payload['gallery_evidence'],evidence);self.assertNotIn('screenshot',payload)
            with store._db() as db:
                record=store._get(db,'r');record['collector_pending']['candidate_import_v1']=True
                record['collector_pending']['candidate_imports']={'shein-us:1':{'state':'confirmed','library_id':42}}
                store._put(db,record)
            class Client:
                research_ledger_enabled=True
                def seal_research_manifest(self,claim,request,intents):return {'request_id':request,'intent_count':len(intents),'coverage':'unknown'}
            self.assertEqual(upload.finish(store,'r',{'company_id':2,'snapshot_id':4,'input_hash':'h'},lambda:None,require_manifest=True,client=Client()),1)
    def test_finish_refuses_unconfirmed_candidate_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','test');plan={'request_id':'r','company_id':2,'case_id':3,'snapshot_id':4,'input_hash':'h'};plan['digest']=canonical_hash(plan)
            candidate={'platform':'shein-us','item_id':'1','image':{'artifact_id':'11'}}
            pending={'candidate_import_v1':True,'result':{'candidates':[candidate]},'candidate_uploads':{'shein-us:1':{'state':'confirmed','artifact_id':'11'}}}
            with store._db() as db:store._put(db,{'request_id':'r','state':'candidate_images_pending','collector_plan':plan,'collector_pending':pending})
            with self.assertRaises(ValueError):upload.finish(store,'r',{'company_id':2,'snapshot_id':4,'input_hash':'h'},lambda:None)
    def test_last_gallery_receipt_triggers_immediate_candidate_import(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','test');plan={'request_id':'r','company_id':2,'case_id':3,'snapshot_id':4,'input_hash':'h'};plan['digest']=canonical_hash(plan)
            raw=png('red');digest=hashlib.sha256(raw).hexdigest();source='https://cdn.example.com/1.png'
            candidate={'platform':'shein-us','item_id':'1','url':'https://us.shein.com/a-p-1.html'}
            pending={'candidate_import_v1':True,'result':{'candidates':[candidate]},'gallery_manifests':{'shein-us:1':{'images':[source]}},'candidate_uploads':{'shein-us:1:0':{'state':'unknown','artifact_id':'11','digest':digest,'source':source,'order':0,'mime_type':'image/png','width':3,'height':4}}}
            with store._db() as db:store._put(db,{'request_id':'r','state':'candidate_images_pending','collector_plan':plan,'collector_pending':pending})
            class Client:
                def artifact(self,id):return {'company_id':2,'case_id':3,'mime_type':'image/png','data':base64.b64encode(raw).decode(),'digest':digest}
            with patch('optimization_worker.candidate_image_upload.import_candidate') as imported:
                upload.reconcile(store,'r',{'company_id':2,'snapshot_id':4,'input_hash':'h'},'shein-us:1','11',Client(),lambda:None,order=0)
                self.assertEqual(imported.call_args.args[3],'shein-us:1')
    def test_candidate_import_reconciles_lost_response_before_retry(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','test')
            with store._db() as db:store._put(db,{'request_id':'r','state':'candidate_images_pending','collector_pending':{}})
            payload={'identity':'shein-us:1','result':{},'screenshot':'abc'}
            class Client:
                calls=0
                def import_research_candidate(self,claim,request,body):
                    self.calls+=1
                    self.assert_unknown()
                    raise OSError('reply lost')
                def assert_unknown(self):
                    self.state=store.inspect('r')['collector_pending']['candidate_imports']['shein-us:1']['state']
                    if self.state!='unknown':raise AssertionError('intent not saved')
                def research_candidate_import_status(self,claim,request,identity):return {'identity':identity,'library_id':42,'screenshot_artifact_id':43,'payload_hash':canonical_hash({k:v for k,v in payload.items() if k!='screenshot'})}
            client=Client()
            with patch('optimization_worker.candidate_image_upload.prepare_candidate_import',return_value=payload):
                result=upload.import_candidate(store,'r',{},'shein-us:1',client,lambda:None)
                self.assertEqual(result['library_id'],42);self.assertEqual(client.calls,1)
                self.assertEqual(store.inspect('r')['collector_pending']['candidate_imports']['shein-us:1']['state'],'confirmed')
    def test_prepare_candidate_import_checks_gallery_and_preserves_candidate_tier(self):
        from optimization_worker.candidate_image_upload import prepare_candidate_import
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','test')
            plan={'request_id':'r','company_id':2,'case_id':3,'snapshot_id':4,'input_hash':'h'};plan['digest']=canonical_hash(plan)
            raw=png('blue'); screen=store._file(raw); digest=hashlib.sha256(raw).hexdigest()
            image={'artifact_id':'11','image_id':'1:0','order':0,'role':'reference','source':'https://cdn.example.test/1.png','mime_type':'image/png','sha256':digest,'width':3,'height':4,'evidence_ids':['e']}
            candidate={'platform':'shein-us','item_id':'1','url':'https://us.shein.com/a-p-1.html','images':[image],'gallery_image_urls':[image['source']]}
            pending={'ledger_v1':True,'artifact_id':'10','digest':'d','result':{'schema_version':'1','evidence':[{'id':'e'}],'status':'empty','reason':'no formal candidates','candidates':[],'supplemental_candidates':[candidate]},
                     'gallery_manifests':{'shein-us:1':{'detail_url':candidate['url'],'images':[image['source']],'screenshot_path':screen,'screenshot_sha256':digest}},
                     'candidate_uploads':{'shein-us:1:0':{'state':'confirmed','artifact_id':'11','digest':digest,'source':image['source'],'order':0,'ledger_v1':True}}}
            with store._db() as db:store._put(db,{'request_id':'r','state':'candidate_images_pending','collector_plan':plan,'collector_pending':pending})
            payload=prepare_candidate_import(store,'r',{'company_id':2,'snapshot_id':4,'input_hash':'h'},'shein-us:1',lambda:None)
            self.assertEqual(payload['result']['supplemental_candidates'],[candidate])
            self.assertEqual(payload['result']['candidates'],[])
            self.assertEqual(payload['evidence_artifact_id'],'10')
            record=store.inspect('r');record['collector_pending']['candidate_uploads']['shein-us:1:0']['state']='unknown'
            with store._db() as db:store._put(db,record)
            with self.assertRaises(ValueError):prepare_candidate_import(store,'r',{'company_id':2,'snapshot_id':4,'input_hash':'h'},'shein-us:1',lambda:None)
    def test_scoped_finish_seals_confirmed_intents_before_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','test')
            plan={'request_id':'r','company_id':2,'case_id':3,'snapshot_id':4,'input_hash':'h'}; plan['digest']=canonical_hash(plan)
            candidate={'platform':'shein-us','item_id':'1','url':'https://us.shein.com/item-p-1.html','image':{'artifact_id':'11'}}
            pending={'ledger_v1':True,'artifact_id':'10','digest':'e','result':{'candidates':[candidate]},'candidate_uploads':{'shein-us:1':{'ledger_v1':True,'state':'confirmed','artifact_id':'11','digest':'a'}}}
            with store._db() as db: store._put(db,{'request_id':'r','state':'candidate_images_pending','collector_plan':plan,'collector_pending':pending})
            class C:
                research_ledger_enabled=True; fail=True
                def seal_research_manifest(self,claim,r,intents):
                    if self.fail: raise OSError('seal reply lost')
                    return {'request_id':r,'intent_count':len(intents),'coverage':'unknown'}
            c=C(); claim={'company_id':2,'snapshot_id':4,'input_hash':'h'}
            with self.assertRaises(ValueError): upload.finish(store,'r',claim,lambda:None)
            with self.assertRaises(OSError): upload.finish(store,'r',claim,lambda:None,client=c)
            self.assertEqual(store.inspect('r')['state'],'candidate_images_pending')
            c.fail=False
            self.assertEqual(upload.finish(store,'r',claim,lambda:None,client=c),1)
            self.assertEqual(store.inspect('r')['state'],'resolved')
    def test_finish_excludes_skipped_candidate_and_retains_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','test')
            plan={'request_id':'r','company_id':2,'case_id':3,'snapshot_id':4,'input_hash':'h'};plan['digest']=canonical_hash(plan)
            first={'platform':'shein-us','item_id':'1','image':{'artifact_id':'11'}}
            skipped={'platform':'shein-us','item_id':'2'}
            pending={'result':{'candidates':[first,skipped]},'gallery_skips':[{'identity':'shein-us:2','reason':'operator_requested'}],
                     'candidate_uploads':{'shein-us:1':{'state':'confirmed','artifact_id':'11'}}}
            with store._db() as db:store._put(db,{'request_id':'r','state':'candidate_images_pending','collector_plan':plan,'collector_pending':pending})
            self.assertEqual(upload.finish(store,'r',{'company_id':2,'snapshot_id':4,'input_hash':'h'},lambda:None),1)
            record=store.inspect('r');self.assertEqual(record['result']['candidates'],[first]);self.assertEqual(record['gallery_skips'],pending['gallery_skips'])

    def test_scoped_upload_lost_receipt_records_unknown_without_repeating(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','test')
            plan={'request_id':'r','company_id':2,'case_id':3,'snapshot_id':4,'input_hash':'h'}; plan['digest']=canonical_hash(plan)
            candidate={'platform':'shein-us','item_id':'1','url':'https://us.shein.com/item-p-1.html','image_url':'https://cdn.example.com/item.png'}
            with store._db() as db: store._put(db,{'request_id':'r','state':'candidate_images_pending','task_type':'research.bestseller','collector_plan':plan,'collector_pending':{'result':{'candidates':[candidate]}}})
            image=Path(tmp)/'image.png'; image.write_bytes(png('red'))
            screen=Path(tmp)/'screen.png'; screen.write_bytes(png('blue'))
            class Client:
                research_ledger_enabled=True
                calls=0
                def create_research_artifact(self,claim,request_id,intent_id,**kwargs):
                    self.calls+=1; raise OSError('lost response')
                def create_artifact(self,*args,**kwargs): raise AssertionError('legacy endpoint used')
            c=Client(); claim={'company_id':2,'snapshot_id':4,'input_hash':'h'}
            with self.assertRaises(OSError): upload.send(store,'r',claim,'shein-us:1',image,screen,c,lambda:None,source=candidate['image_url'])
            pending=store.inspect('r')['collector_pending']['candidate_uploads']['shein-us:1']
            self.assertEqual((pending['state'],pending['ledger_v1']),('unknown',True))
            with self.assertRaises(ValueError): upload.send(store,'r',claim,'shein-us:1',image,screen,c,lambda:None,source=candidate['image_url'])
            self.assertEqual(c.calls,1)
    def test_lost_upload_does_not_repeat_and_reconcile_binds_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','test')
            record={'request_id':'r','state':'candidate_images_pending','task_type':'research.bestseller',
                    'collector_plan':{'company_id':2,'case_id':3,'snapshot_id':4,'input_hash':'h'},
                    'collector_pending':{'result':{'candidates':[{'platform':'shein-us','item_id':'1','url':'https://us.shein.com/item-p-1.html','image_url':'https://cdn.example.com/item.png'}]}}}
            record['collector_plan']['request_id']='r'
            record['collector_plan']['digest']=canonical_hash(record['collector_plan'])
            with store._db() as db: store._put(db,record)
            image=Path(tmp)/'image.png';image.write_bytes(png('red'))
            screenshot=Path(tmp)/'screen.png';screenshot.write_bytes(png('blue'))
            class Client:
                calls=0
                def create_artifact(self,case_id,**kw):
                    self.calls+=1; self.raw=kw['data']; raise OSError('lost response')
                def artifact(self,id):
                    return {'company_id':2,'case_id':3,'mime_type':'image/png','data':base64.b64encode(self.raw).decode(), 'digest':hashlib.sha256(self.raw).hexdigest()}
            c=Client(); claim={'company_id':2,'snapshot_id':4,'input_hash':'h'}
            store.enqueue=lambda *args: None
            provider=SessionProvider(store)
            with self.assertRaises(SessionPending): provider.run('research.bestseller',{}, {},'r')
            with self.assertRaises(ValueError): upload.send(store,'r',claim,'shein-us:1',image,screenshot,c,lambda:None,source='https://evil.example/other.png')
            with self.assertRaises(ValueError): upload.finish(store,'r',claim,lambda:None)
            with self.assertRaises(OSError): upload.send(store,'r',claim,'shein-us:1',image,screenshot,c,lambda:None,source='https://cdn.example.com/item.png')
            with self.assertRaises(ValueError): upload.send(store,'r',claim,'shein-us:1',image,screenshot,c,lambda:None,source='https://cdn.example.com/item.png')
            self.assertEqual(c.calls,1)
            upload.reconcile(store,'r',claim,'shein-us:1','8',c,lambda:None)
            r=store.inspect('r'); self.assertEqual(r['collector_pending']['result']['candidates'][0]['image']['artifact_id'],'8')
            self.assertEqual(r['collector_pending']['candidate_uploads']['shein-us:1']['state'],'confirmed')
            with self.assertRaises(ValueError): upload.finish(store,'r',claim,lambda:None, require_manifest=True)
            self.assertEqual(upload.finish(store,'r',claim,lambda:None),1)
            self.assertEqual(store.inspect('r')['state'],'resolved')
            self.assertEqual(provider.run('research.bestseller',{}, {},'r')['candidates'][0]['image']['artifact_id'],'8')

    def test_known_receipt_is_saved_before_fence_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','test')
            record={'request_id':'r','state':'candidate_images_pending','task_type':'research.bestseller',
                    'collector_plan':{'request_id':'r','company_id':2,'case_id':3,'snapshot_id':4,'input_hash':'h'},
                    'collector_pending':{'result':{'candidates':[{'platform':'shein-us','item_id':'1','url':'https://us.shein.com/item-p-1.html','image_url':'https://cdn.example.com/item.png'}]}}}
            record['collector_plan']['digest']=canonical_hash(record['collector_plan'])
            with store._db() as db: store._put(db,record)
            image=Path(tmp)/'image.png';image.write_bytes(png('red'))
            screen=Path(tmp)/'screen.png';screen.write_bytes(png('blue'))
            class Client:
                def create_artifact(self,case_id,**kw):
                    return {'artifact_id':8,'digest':hashlib.sha256(kw['data']).hexdigest()}
            calls=[]
            def fence():
                calls.append(1)
                if len(calls)>1: raise RuntimeError('lease lost')
            claim={'company_id':2,'snapshot_id':4,'input_hash':'h'}
            with self.assertRaises(RuntimeError):
                upload.send(store,'r',claim,'shein-us:1',image,screen,Client(),fence,source='https://cdn.example.com/item.png')
            pending=store.inspect('r')['collector_pending']['candidate_uploads']['shein-us:1']
            self.assertEqual(pending['artifact_id'],'8')
            self.assertEqual(pending['state'],'unknown')

    def test_ordered_gallery_requires_all_confirmed_images_and_immutable_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','test')
            plan={'request_id':'r','company_id':2,'case_id':3,'snapshot_id':4,'input_hash':'h'}; plan['digest']=canonical_hash(plan)
            candidate={'platform':'shein-us','item_id':'1','url':'https://us.shein.com/item-p-1.html','image_url':'https://cdn.example.com/thumbnail.png'}
            with store._db() as db: store._put(db,{'request_id':'r','state':'candidate_images_pending','collector_plan':plan,'collector_pending':{'result':{'candidates':[candidate]}}})
            claim={'company_id':2,'snapshot_id':4,'input_hash':'h'}
            image=Path(tmp)/'image.png'; image.write_bytes(png('red'))
            screen=Path(tmp)/'screen.png'; screen.write_bytes(png('blue'))
            class Client:
                def __init__(self): self.items={}
                def create_artifact(self,case_id,**kw):
                    raw=kw['data']; n=str(len(self.items)+1); self.items[n]={'company_id':2,'case_id':3,'mime_type':kw['mime_type'],'data':base64.b64encode(raw).decode(),'digest':hashlib.sha256(raw).hexdigest()}; return {'artifact_id':n,'digest':self.items[n]['digest']}
                def artifact(self,id): return self.items[str(id)]
            c=Client(); urls=['https://cdn.example.com/1.png','https://cdn.example.com/2.png']
            upload.bind_gallery(store,'r',claim,'shein-us:1',{'detail_url':candidate['url'],'images':urls},screen,lambda:None)
            with self.assertRaises(ValueError): upload.bind_gallery(store,'r',claim,'shein-us:1',{'detail_url':candidate['url'],'images':urls[::-1]},screen,lambda:None)
            with self.assertRaises(ValueError): upload.send(store,'r',claim,'shein-us:1',image,screen,c,lambda:None,source=urls[1],order=0)
            upload.send(store,'r',claim,'shein-us:1',image,screen,c,lambda:None,source=urls[0],order=0)
            with self.assertRaises(ValueError): upload.finish(store,'r',claim,lambda:None)
            image.write_bytes(png('green'))
            upload.send(store,'r',claim,'shein-us:1',image,screen,c,lambda:None,source=urls[1],order=1)
            with store._db() as db:
                record=store._get(db,'r'); receipt=record['collector_pending']['candidate_uploads']['shein-us:1:1']; original=receipt['artifact_id']; receipt['artifact_id']='999'; store._put(db,record)
            with self.assertRaises(ValueError): upload.finish(store,'r',claim,lambda:None, require_manifest=True)
            with store._db() as db:
                record=store._get(db,'r'); record['collector_pending']['candidate_uploads']['shein-us:1:1']['artifact_id']=original; store._put(db,record)
            self.assertEqual(upload.finish(store,'r',claim,lambda:None, require_manifest=True),1)
            result=store.inspect('r')['result']['candidates'][0]
            self.assertEqual(result['gallery_image_urls'],urls)
            self.assertEqual([x['source'] for x in result['images']],urls)
            self.assertEqual([x['order'] for x in result['images']],[0,1])
            self.assertEqual(len({x['image_id'] for x in result['images']}), 2)

    def test_gallery_lost_receipt_fences_retry_by_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','test'); plan={'request_id':'r','company_id':2,'case_id':3,'snapshot_id':4,'input_hash':'h'}; plan['digest']=canonical_hash(plan)
            candidate={'platform':'shein-us','item_id':'1','url':'https://us.shein.com/item-p-1.html','image_url':'https://cdn.example.com/thumb.png'}
            with store._db() as db: store._put(db,{'request_id':'r','state':'candidate_images_pending','collector_plan':plan,'collector_pending':{'result':{'candidates':[candidate]}}})
            claim={'company_id':2,'snapshot_id':4,'input_hash':'h'}; image=Path(tmp)/'x.png'; image.write_bytes(png('red')); screen=Path(tmp)/'s.png'; screen.write_bytes(png('blue'))
            class Client:
                calls=0
                def create_artifact(self,case_id,**kw): self.calls+=1; self.raw=kw['data']; raise OSError('lost receipt')
                def artifact(self,id): return {'company_id':2,'case_id':3,'mime_type':'image/png','data':base64.b64encode(self.raw).decode(),'digest':hashlib.sha256(self.raw).hexdigest()}
            c=Client(); url='https://cdn.example.com/1.png'
            upload.bind_gallery(store,'r',claim,'shein-us:1',{'detail_url':candidate['url'],'images':[url]},screen,lambda:None)
            with self.assertRaises(OSError): upload.send(store,'r',claim,'shein-us:1',image,screen,c,lambda:None,source=url,order=0)
            with self.assertRaises(ValueError): upload.send(store,'r',claim,'shein-us:1',image,screen,c,lambda:None,source=url,order=0)
            self.assertEqual(c.calls,1)
            self.assertEqual(upload.reconcile(store,'r',claim,'shein-us:1','9',c,lambda:None,order=0)['artifact_id'],'9')
            self.assertEqual(upload.finish(store,'r',claim,lambda:None),1)

    def test_gallery_allows_31_observed_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=SessionStore(Path(tmp)/'host.sqlite','test'); plan={'request_id':'r','company_id':2,'case_id':3,'snapshot_id':4,'input_hash':'h'};plan['digest']=canonical_hash(plan)
            candidate={'platform':'shein-us','item_id':'1','url':'https://us.shein.com/item-p-1.html','image_url':'https://cdn.example.com/thumb.png'}
            with store._db() as db: store._put(db,{'request_id':'r','state':'candidate_images_pending','collector_plan':plan,'collector_pending':{'result':{'candidates':[candidate]}}})
            screen=Path(tmp)/'s.png';screen.write_bytes(png('blue'));claim={'company_id':2,'snapshot_id':4,'input_hash':'h'}
            urls=['https://cdn.example.com/'+str(i)+'.png' for i in range(31)]
            self.assertEqual(upload.bind_gallery(store,'r',claim,'shein-us:1',{'detail_url':candidate['url'],'images':urls},screen,lambda:None),31)
            self.assertEqual(store.inspect('r')['collector_pending']['gallery_manifests']['shein-us:1']['images'],urls)

class RankedAttemptTest(unittest.TestCase):
    def exercise(self, attempts=0, lost=False, budget=True, code=None):
        from unittest.mock import Mock, patch
        from optimization_worker.client import APIError
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'host.sqlite'
            store = SessionStore(path,'test')
            identity = 'shein-us:1'
            payload = dict(identity=identity, gallery_evidence={'variant':'blue'})
            digest = canonical_hash(payload)
            receipt = dict(identity=identity,library_id=3,payload_hash=digest,
                           gallery_evidence_sha256=canonical_hash(payload['gallery_evidence']))
            imports = {identity:dict(state='unknown',digest=digest,attempts=attempts,reason='gallery_conflict')} if attempts else {}
            if attempts is None:
                imports[identity] = dict(state='unknown',digest=digest)
            pending = dict(result=dict(ranking_manifest={'k':10}),candidate_imports=imports)
            with store._db() as db:
                store._put(db,dict(request_id='r',state='candidate_images_pending',collector_pending=pending))
            client = Mock(spec=['research_candidate_import_status','import_research_candidate'])
            client.import_research_candidate.side_effect = TimeoutError() if lost else APIError(409,code=code)
            client.research_candidate_import_status.return_value = receipt if lost else None
            with patch.object(upload,'prepare_candidate_import',return_value=payload):
                for i in range(500):
                    if i==1:
                        store = SessionStore(path,'test')
                    upload.import_candidate(store,'r',{},identity,client,lambda:None,budget_ok=lambda:budget)
            return store.inspect('r'),client.import_research_candidate.call_count,client.research_candidate_import_status.call_count

    def test_ranked_conflict_stops_after_two_posts(self):
        record, count, reads = self.exercise()
        self.assertTrue(0 < count <= 2)
        self.assertLessEqual(reads,2)
        self.assertEqual(record['reason'],'ranked_import_conflict')
        self.assertEqual(self.exercise(code='rank_order_conflict')[1],1)

    def test_legacy_attempts_pause_before_post(self):
        self.assertEqual(self.exercise(attempts=493)[1],0)

    def test_legacy_missing_counter_only_checks_receipt(self):
        record,count,reads = self.exercise(attempts=None)
        self.assertEqual((record['reason'],count,reads),('ranked_receipt_unknown',0,2))
        self.assertEqual(self.exercise(attempts=None,lost=True)[1:],(0,1))

    def test_timeout_recovers_receipt_without_resend(self):
        record,count,reads = self.exercise(lost=True)
        self.assertEqual((count,reads),(1,1))
        self.assertEqual(record['collector_pending']['candidate_imports']['shein-us:1']['library_id'],3)

    def test_no_post_after_budget(self):
        record,count,_ = self.exercise(budget=False)
        self.assertEqual((record['reason'],count),('ranked_budget_exhausted',0))

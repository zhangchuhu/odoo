import unittest

from optimization_worker.home_suggestion_bootstrap import make_bootstrap, validate_bootstrap


class BootstrapTests(unittest.TestCase):
    def test_unbound_browser_suggestion_bridge_end_to_end(self):
        import base64,hashlib,io,json,re,tempfile
        from pathlib import Path
        from unittest.mock import patch
        from PIL import Image
        from optimization_worker.host_session import SessionStore
        from optimization_worker.research_return_bridge import build_bridge
        request='a1a1a1a1-1234-4234-8234-123456789abc';claim={'id':42,'company_id':2,'snapshot_id':3,'lease_epoch':1,'input_hash':'abc','task_type':'research.bestseller','payload':{'site_id':'MLM'}}
        doc=(Path(__file__).resolve().parents[1]/'RESEARCH_BRIDGE.md').read_text();profile=json.loads(re.findall(r'```json\n(.*?)\n```',doc,re.S)[-1])['visual_profile']
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);out=io.BytesIO();Image.new('RGB',(20,20),'red').save(out,format='PNG');raw=out.getvalue();sha=hashlib.sha256(raw).hexdigest()
            config={'strategy':'card-home-v4'};snapshot={'case_id':4,'snapshot_id':3,'payload':{'source_image_artifact_ids':['1'],'collection_config':config}}
            store=SessionStore(root/'session.db','test');store.enqueue(request,'research.bestseller',claim['payload'],{'snapshot':snapshot,'artifacts':{'1':{'case_id':4,'company_id':2,'data':base64.b64encode(raw).decode(),'digest':sha}}})
            with patch('optimization_worker.host_session.worker_records',return_value=[{'request_id':request,'claim':claim}]),patch('optimization_worker.host_session.fence'):
                bridge=build_bridge(request,object(),store,'unused',ledger_path_override=root/'ledger.db')
                self.assertEqual(bridge.call(request,'prepare_suggestions',{'source_artifact_id':'1','viewed_source_sha256':sha,'category':profile['category_code'],'anchor':profile['query_seeds'][0]}),{'accepted':True})
                body={'page_url':'https://www.mercadolibre.com.mx/','prefix':'vestido','visible_input':'vestido','state':'observed',
                      'suggestions':[{'text':'vestido mujer boda','position':1}],'screenshot':raw}
                self.assertEqual(bridge.call(request,'record_suggestions',body),{'accepted':True})
                self.assertEqual(bridge.call(request,'record_suggestions',body),{'accepted':True})
                result=bridge.call(request,'seal_suggestions',{'profile':profile})['selection']['queries']
                self.assertEqual(result[1]['source'],'platform_suggestion')
                self.assertEqual(result[2]['source'],'image_fallback')
                bridge.close()
    def test_final_selection_is_bound_to_verified_suggestion_read(self):
        import base64, hashlib, io, json, re, sqlite3, tempfile
        from datetime import datetime,timezone
        from pathlib import Path
        from PIL import Image
        from optimization_worker.host_session import SessionStore
        from optimization_worker.home_suggestion_bootstrap import bind_bootstrap,seal_suggestion_plan
        from optimization_worker.home_suggestion_checkpoint import initialize,save_read,save_observation
        request='a1a1a1a1-1234-4234-8234-123456789abc';claim={'id':42,'company_id':2,'snapshot_id':3,'lease_epoch':1,'input_hash':'abc','task_type':'research.bestseller','payload':{'site_id':'MLM'}}
        doc=(Path(__file__).resolve().parents[1]/'RESEARCH_BRIDGE.md').read_text();plan=json.loads(re.findall(r'```json\n(.*?)\n```',doc,re.S)[-1]);profile=plan['visual_profile']
        with tempfile.TemporaryDirectory() as tmp:
            out=io.BytesIO();Image.new('RGB',(2,2),'red').save(out,format='PNG');raw=out.getvalue();sha=hashlib.sha256(raw).hexdigest()
            config={'platform':'mercado-libre-mx','result_limit':10,'min_sold':500,'min_reviews':50,'min_rating':4.1,
                    'strategy':'card-home-v4','initial_query_count':3,'max_expansion_queries':6,
                    'max_pages_per_query':1,'sales_known_target':100,'top_per_query':30,'visual_limit':30}
            snapshot={'case_id':4,'snapshot_id':3,'payload':{'source_image_artifact_ids':['1'],'collection_config':config}}
            store=SessionStore(Path(tmp)/'session.db','test');store.enqueue(request,'research.bestseller',claim['payload'],{'snapshot':snapshot,'artifacts':{'1':{'case_id':4,'company_id':2,'data':base64.b64encode(raw).decode(),'digest':sha}}})
            draft=bind_bootstrap(store,request,claim,'1',sha,profile['category_code'],profile['query_seeds'][0],fence=lambda:True)
            db=sqlite3.connect(':memory:');self.addCleanup(db.close);initialize(db);scope=(request,draft['digest'],1)
            base={'prefix':profile['query_seeds'][0],'observed_at':datetime.now(timezone.utc).isoformat(),'evidence_sha256':sha}
            with self.assertRaisesRegex(ValueError,'Suggestion read required'):
                seal_suggestion_plan(store,request,claim,db,profile,fence=lambda:True)
            save_read(db,scope,dict(base,state='observed'),fence=lambda:True,verify_evidence=lambda _:True)
            save_observation(db,scope,dict(base,text='vestido mujer boda',position=1),fence=lambda:True,verify_evidence=lambda _:True)
            save_observation(db,scope,dict(base,text='vestido mujer fiesta',position=2),fence=lambda:True,verify_evidence=lambda _:True)
            save_observation(db,scope,dict(base,text='vestido mujer casual',position=3),fence=lambda:True,verify_evidence=lambda _:True)
            selected=seal_suggestion_plan(store,request,claim,db,profile,fence=lambda:True)
            self.assertEqual(selected[1]['source'],'platform_suggestion')
            self.assertIn(selected[1]['observed_text'], selected[1]['text'])
            self.assertEqual(selected[2]['source'],'platform_suggestion')
            self.assertEqual(seal_suggestion_plan(store,request,claim,db,profile,fence=lambda:True),selected)
            from optimization_worker.home_suggestion_bootstrap import available_expansion
            expansion=available_expansion(store,request,claim,db,[v['text'] for v in selected],fence=lambda:True)
            self.assertEqual([r['text'] for r in expansion],['vestido mujer casual fiesta'])
            from optimization_worker.collector_cli import bind_plan
            primary={'category':profile['category_code'],'components':'one_piece','length':'long','shoulders':'regular','structure':'one_piece','silhouette':'a_line','fit':'loose','sleeve_length':'short'}
            final={'platform':'mercado-libre-mx','queries':[v['text'] for v in selected],'category':profile['category_code'],'result_limit':10,
                   'source_artifact_id':'1','viewed_source_sha256':sha,'visual_profile':profile,'strategy':'card-home-v4',
                   'design_profile':{'primary':primary,'secondary':[],'styles':[],'occasions':[]}}
            digest=bind_plan(store,request,claim,final)
            self.assertEqual(bind_plan(store,request,claim,final),digest)
            with self.assertRaises(ValueError):bind_plan(store,request,claim,dict(final,queries=['vestido','vestido mujer x','vestido mujer y']))
            from optimization_worker.home_suggestion_bootstrap import restore_home_suggestions
            new_request='b1a1a1a1-1234-4234-8234-123456789abc';new_claim=dict(claim,lease_epoch=2)
            store.enqueue(new_request,'research.bestseller',claim['payload'],{'snapshot':snapshot,'artifacts':{'1':{'case_id':4,'company_id':2,'data':base64.b64encode(raw).decode(),'digest':sha}}})
            with self.assertRaises(ValueError):restore_home_suggestions(store,request,new_request,claim,new_claim,db,final,authorize=lambda:False,fence=lambda:True)
            with self.assertRaises(ValueError):restore_home_suggestions(store,request,new_request,claim,dict(new_claim,company_id=99),db,final,authorize=lambda:True,fence=lambda:True)
            restore_home_suggestions(store,request,new_request,claim,new_claim,db,final,authorize=lambda:True,fence=lambda:True)
            self.assertEqual(store.inspect(new_request)['suggestion_selection']['queries'],selected)
            self.assertEqual(len(available_expansion(store,new_request,new_claim,db,[v['text'] for v in selected],fence=lambda:True)),1)
            from optimization_worker.collector_cli import import_evidence
            from optimization_worker.tab_receipt_store import TabReceiptStore
            from unittest.mock import patch
            ledger=TabReceiptStore(str(Path(tmp)/'collection.db'));search_scope=(request,digest,1)
            ledger.card_home_state(*search_scope,final['queries'],lambda:True)
            with sqlite3.connect(ledger.path) as saved:
                for i in range(3):
                    saved.execute('INSERT INTO card_v3_pages VALUES (?,?,?,?,?,?)',(*search_scope,i,1,'home_complete'))
                    saved.execute('INSERT INTO card_v3_page_evidence VALUES (?,?,?,?,?,?,?,?,?)',(*search_scope,i,1,'https://listado.mercadolibre.com.mx/example','d'*32,'{"no_results":true}',3))
                from optimization_worker.card_sales_v3_pipeline import freeze_queue
                freeze_queue(saved,search_scope,plan_exhausted=True,fence=lambda:True,homepage_only=True)
            evidence={'task_record_id':'rec'+request.replace('-',''),'v3_observations':{}}
            class Client:research_ledger_enabled=True
            with patch('optimization_worker.visual_v3_finalize.snapshot_evidence',return_value=evidence), \
                 patch('optimization_worker.visual_v3_finalize.build_result',return_value={'candidates':[]}), \
                 patch('optimization_worker.research_upload.upload',side_effect=lambda *a,**k:{'artifact_id':9,'digest':hashlib.sha256(a[6]).hexdigest()}), \
                 patch('optimization_worker.collector_cli.reconcile_evidence',return_value=0):
                with sqlite3.connect(ledger.path) as saved:
                    deleted=saved.execute('SELECT * FROM card_v3_page_evidence WHERE query_index=2').fetchone()
                    saved.execute('DELETE FROM card_v3_page_evidence WHERE query_index=2')
                with self.assertRaisesRegex(ValueError,'Verified homepage evidence required'):
                    import_evidence(store,request,claim,evidence,'2026-11-26T00:00:00Z',Client(),lambda:None,tab_receipts=ledger)
                with sqlite3.connect(ledger.path) as saved:saved.execute('INSERT INTO card_v3_page_evidence VALUES (?,?,?,?,?,?,?,?,?)',deleted)
                self.assertEqual(import_evidence(store,request,claim,evidence,'2026-11-26T00:00:00Z',Client(),lambda:None,tab_receipts=ledger),0)
    def test_explicit_unavailable_does_not_claim_observed_suggestions(self):
        import base64,hashlib,io,json,re,sqlite3,tempfile
        from pathlib import Path
        from PIL import Image
        from optimization_worker.host_session import SessionStore
        from optimization_worker.home_suggestion_bootstrap import bind_bootstrap,mark_suggestions_unavailable,seal_suggestion_plan,restore_home_suggestions
        from optimization_worker.home_suggestion_checkpoint import initialize
        request='a1a1a1a1-1234-4234-8234-123456789abc';claim={'id':42,'company_id':2,'snapshot_id':3,'lease_epoch':1,'input_hash':'abc','task_type':'research.bestseller','payload':{'site_id':'MLM'}}
        doc=(Path(__file__).resolve().parents[1]/'RESEARCH_BRIDGE.md').read_text();profile=json.loads(re.findall(r'```json\n(.*?)\n```',doc,re.S)[-1])['visual_profile']
        with tempfile.TemporaryDirectory() as tmp:
            out=io.BytesIO();Image.new('RGB',(2,2),'red').save(out,format='PNG');raw=out.getvalue();sha=hashlib.sha256(raw).hexdigest()
            snap={'case_id':4,'snapshot_id':3,'payload':{'source_image_artifact_ids':['1']}}
            store=SessionStore(Path(tmp)/'host','test');store.enqueue(request,'research.bestseller',claim['payload'],{'snapshot':snap,'artifacts':{'1':{'case_id':4,'company_id':2,'data':base64.b64encode(raw).decode(),'digest':sha}}})
            bind_bootstrap(store,request,claim,'1',sha,profile['category_code'],profile['query_seeds'][0],fence=lambda:True)
            with self.assertRaises(ValueError):mark_suggestions_unavailable(store,request,claim,'captcha',fence=lambda:True)
            mark_suggestions_unavailable(store,request,claim,'page_unavailable',fence=lambda:True)
            db=sqlite3.connect(':memory:');self.addCleanup(db.close);initialize(db)
            selected=seal_suggestion_plan(store,request,claim,db,profile,fence=lambda:True)
            self.assertEqual([row['source'] for row in selected],['category_anchor','image_fallback','image_fallback'])
            self.assertEqual(store.inspect(request)['suggestion_unavailable']['source'],'host_report')
            mark_suggestions_unavailable(store,request,claim,'page_unavailable',fence=lambda:True)
            plan={'visual_profile':profile,'queries':[row['text'] for row in selected],'source_artifact_id':'1','viewed_source_sha256':sha}
            with store._db() as host_db:
                record=store._get(host_db,request);record['collector_plan']={'plan':plan};store._put(host_db,record)
            new_request='b1a1a1a1-1234-4234-8234-123456789abc';new_claim=dict(claim,lease_epoch=2)
            store.enqueue(new_request,'research.bestseller',claim['payload'],{'snapshot':snap,'artifacts':{'1':{'case_id':4,'company_id':2,'data':base64.b64encode(raw).decode(),'digest':sha}}})
            restore_home_suggestions(store,request,new_request,claim,new_claim,db,plan,authorize=lambda:True,fence=lambda:True)
            self.assertEqual(store.inspect(new_request)['suggestion_unavailable']['reason'],'page_unavailable')
    def test_bootstrap_checks_source_and_persists_idempotently(self):
        import base64, hashlib, io, tempfile
        from pathlib import Path
        from PIL import Image
        from optimization_worker.host_session import SessionStore
        from optimization_worker.home_suggestion_bootstrap import bind_bootstrap
        request='a1a1a1a1-1234-4234-8234-123456789abc'
        claim={'id':42,'company_id':2,'snapshot_id':3,'lease_epoch':1,'input_hash':'abc','task_type':'research.bestseller','payload':{'site_id':'MLM'}}
        with tempfile.TemporaryDirectory() as tmp:
            out=io.BytesIO();Image.new('RGB',(2,2),'red').save(out,format='PNG');raw=out.getvalue();sha=hashlib.sha256(raw).hexdigest()
            snap={'case_id':4,'snapshot_id':3,'payload':{'source_image_artifact_ids':['1']}}
            artifact={'case_id':4,'company_id':2,'data':base64.b64encode(raw).decode(),'digest':sha}
            store=SessionStore(Path(tmp)/'session.db','test');store.enqueue(request,'research.bestseller',claim['payload'],{'snapshot':snap,'artifacts':{'1':artifact}})
            first=bind_bootstrap(store,request,claim,'1',sha,'womens_skirt_set','conjunto mujer falda',fence=lambda:True)
            self.assertEqual(bind_bootstrap(store,request,claim,'1',sha,'womens_skirt_set','conjunto mujer falda',fence=lambda:True),first)
            with self.assertRaises(ValueError):bind_bootstrap(store,request,claim,'1','b'*64,'womens_skirt_set','conjunto mujer falda',fence=lambda:True)
            with self.assertRaises(ValueError):bind_bootstrap(store,request,claim,'1',sha,'womens_skirt_set','conjunto mujer falda',fence=lambda:False)
    def test_scope_is_bound_to_task_source_and_lease(self):
        claim={'id':42,'company_id':2,'snapshot_id':3,'lease_epoch':1,'input_hash':'abc','task_type':'research.bestseller'}
        request='a1a1a1a1-1234-4234-8234-123456789abc'
        draft=make_bootstrap(claim,request,'a'*64,'womens_skirt_set','conjunto mujer falda')
        self.assertTrue(validate_bootstrap(draft,claim,request))
        self.assertFalse(validate_bootstrap(draft,dict(claim,lease_epoch=2),request))
        self.assertFalse(validate_bootstrap(draft,claim,'b1a1a1a1-1234-4234-8234-123456789abc'))
        self.assertFalse(validate_bootstrap(dict(draft,anchor='conjunto mujer pantalon'),claim,request))

    def test_rejects_unsupported_category_and_invalid_image(self):
        claim={'id':42,'company_id':2,'snapshot_id':3,'lease_epoch':1,'input_hash':'abc','task_type':'research.bestseller'}
        request='a1a1a1a1-1234-4234-8234-123456789abc'
        with self.assertRaises(ValueError):make_bootstrap(claim,request,'bad','womens_skirt_set','conjunto mujer falda')
        with self.assertRaises(ValueError):make_bootstrap(claim,request,'a'*64,'unknown','conjunto mujer falda')


class ShirtDressPilotTests(unittest.TestCase):
    def setUp(self):
        import base64
        import hashlib
        import io
        import os
        import sqlite3
        import tempfile
        from unittest.mock import patch
        from PIL import Image
        from optimization_worker.host_session import SessionStore
        from optimization_worker.home_suggestion_bootstrap import bind_bootstrap
        from optimization_worker.home_suggestion_checkpoint import initialize
        from optimization_worker.tests.test_shein_research_terms import fixture
        from pathlib import Path

        gate = patch.dict(os.environ, SHEIN_DRESS_V4_SNAPSHOTS='4,5')
        gate.start()
        self.addCleanup(gate.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = SessionStore(self.root / 'host', 'test')
        self.path = self.root / 'ledger'
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        initialize(self.db)
        self.id = 'a1a1a1a1-1234-4234-8234-123456789abc'
        record, self.claim, self.profile = fixture()
        self.context = record['context']
        self.context['snapshot']['payload']['collection_config'].update(
            min_reviews=0, min_rating=0, initial_query_count=3, max_expansion_queries=6,
            max_pages_per_query=1, sales_known_target=30, top_per_query=30, min_sold=1000)
        buf = io.BytesIO()
        Image.new('RGB', (12, 12), 'red').save(buf, format='PNG')
        self.sha = hashlib.sha256(buf.getvalue()).hexdigest()
        self.context['artifacts']['1'] = dict(company_id=7, case_id=4, digest=self.sha,
            data=base64.b64encode(buf.getvalue()).decode())
        from optimization_worker.domain import canonical_hash
        facts = self.context['artifacts']['2']
        facts['payload']['evidence'][0]['source'] = 'artifact:1:sha256:' + self.sha
        facts['digest'] = canonical_hash(facts['payload'])
        self.store.enqueue(self.id, 'research.bestseller', self.claim['payload'], self.context)
        self.draft = bind_bootstrap(self.store, self.id, self.claim, '1', self.sha, 'dress',
                                    self.profile['query_seeds'][0], fence=lambda: True)

    def seal(self, observed=False):
        from datetime import datetime, timezone
        from optimization_worker.home_suggestion_bootstrap import mark_suggestions_unavailable, seal_suggestion_plan
        from optimization_worker.home_suggestion_checkpoint import save_read, save_observation
        if observed:
            scope = (self.id, self.draft['digest'], 1)
            proof = dict(prefix=self.draft['anchor'], evidence_sha256=self.sha,
                         observed_at=datetime.now(timezone.utc).isoformat())
            options = dict(fence=lambda: True, verify_evidence=lambda sha: sha == self.sha)
            save_read(self.db, scope, dict(proof, state='observed'), **options)
            save_observation(self.db, scope, dict(proof, text='button down shirt dress', position=1), **options)
            for position, text in enumerate(['short sleeve maxi dress', 'button down maxi dresses'], 2):
                save_observation(self.db, scope, dict(proof, text=text, position=position), **options)
            self.db.commit()
        else:
            mark_suggestions_unavailable(self.store, self.id, self.claim, 'suggestions_unavailable',
                                         fence=lambda: True)
        seal_suggestion_plan(self.store, self.id, self.claim, self.db, self.profile, fence=lambda: True)
        return self.store.inspect(self.id)['suggestion_selection']

    def bind(self, selection, *, result_limit=10):
        from optimization_worker.collector_cli import bind_plan
        primary = dict(category='dress', components='one_piece', length='maxi', shoulders='regular',
                       structure='shirt collar button front', silhouette='A-line',
                       fit='fitted waist', sleeve_length='short sleeve')
        self.plan = dict(platform='shein-us', queries=[q['text'] for q in selection['queries']],
                         category='dress', result_limit=result_limit, source_artifact_id='1',
                         viewed_source_sha256=self.sha, visual_profile=self.profile, strategy='shein-home-v1',
                         design_profile=dict(primary=primary, secondary=[], styles=[], occasions=[]))
        return bind_plan(self.store, self.id, self.claim, self.plan)

    def test_sealed_selection_survives_gate_change_and_new_lease(self):
        import os
        from optimization_worker.home_suggestion_bootstrap import restore_home_suggestions, available_expansion
        from optimization_worker.tests.test_shein_research_terms import EXPECTED
        selection = self.seal()
        self.assertEqual(selection['search_term_version'], 4)
        self.assertEqual(selection['queries'], selection['search_tiers'][:3])
        os.environ.pop('SHEIN_DRESS_V4_SNAPSHOTS')
        self.assertEqual(self.seal(), selection)
        self.bind(selection)
        new_id = 'b' + self.id[1:]
        claim = dict(self.claim, lease_epoch=2)
        self.store.enqueue(new_id, 'research.bestseller', claim['payload'], self.context)
        restore_home_suggestions(self.store, self.id, new_id, self.claim, claim, self.db, self.plan,
                                 authorize=lambda: True, fence=lambda: True)
        self.assertEqual(self.store.inspect(new_id)['suggestion_selection'], selection)
        for count in (3, 4, 9):
            remaining = available_expansion(self.store, new_id, claim, self.db,
                                            EXPECTED[:count], fence=lambda: True)
            self.assertEqual([q['text'] for q in remaining], EXPECTED[count:])

    def test_old_v4_replays_with_its_original_rejection_counts(self):
        from optimization_worker.home_suggestion_bootstrap import validate_v4_selection, _research_meta
        from optimization_worker.shein_research_terms import research_inputs
        selection = self.seal()
        self.assertEqual(selection['research_meta']['filter_revision'], 3)
        record = self.store.inspect(self.id)
        selection['research_meta'] = _research_meta(self.claim, research_inputs(record,self.claim,self.profile,revision=2),
                                                   selection['search_tiers'], self.profile, revision=2)
        validate_v4_selection(selection, record, self.claim)
        old = research_inputs(record, self.claim, self.profile, revision=1)
        selection['research_meta'] = _research_meta(
            self.claim, old, selection['search_tiers'], self.profile, revision=1)
        self.assertNotIn('filter_revision', selection['research_meta'])
        validate_v4_selection(selection, record, self.claim)
        selection['research_meta']['filter_revision'] = 99
        with self.assertRaises(ValueError):
            validate_v4_selection(selection, record, self.claim)

    def test_proven_observation_and_tampering(self):
        from optimization_worker.home_suggestion_bootstrap import available_expansion
        selection = self.seal(observed=True)
        self.assertEqual(selection['queries'][0]['text'], 'button down shirt dress')
        self.assertEqual(selection['queries'][0]['source'], 'platform_suggestion')
        self.bind(selection)
        with self.store._db() as db:
            record = self.store._get(db, self.id)
            record['suggestion_selection']['search_tiers'][4]['text'] = 'wrong dress'
            self.store._put(db, record)
        with self.assertRaises(ValueError):
            available_expansion(self.store, self.id, self.claim, self.db, [], fence=lambda: True)

    def test_v2_does_not_upgrade_on_reentry(self):
        import os
        os.environ['SHEIN_DRESS_V4_SNAPSHOTS'] = '5,bad'
        old = self.seal()
        self.assertEqual(old['search_term_version'], 2)
        os.environ['SHEIN_DRESS_V4_SNAPSHOTS'] = '5'
        self.assertEqual(self.seal(), old)

    def test_expired_fallback_does_not_restore(self):
        from optimization_worker.home_suggestion_bootstrap import restore_home_suggestions
        self.bind(self.seal())
        with self.store._db() as db:
            record = self.store._get(db, self.id)
            record['suggestion_unavailable']['observed_at'] = '2001-01-01T00:00:00+00:00'
            self.store._put(db, record)
        with self.assertRaisesRegex(ValueError, 'expired'):
            restore_home_suggestions(self.store, self.id, 'b'+self.id[1:], self.claim,
                                     dict(self.claim, lease_epoch=2), self.db, self.plan,
                                     authorize=lambda: True, fence=lambda: True)

    def test_real_search_next_uses_all_sealed_terms(self):
        from unittest.mock import Mock, patch
        from optimization_worker.research_return_bridge import build_bridge
        from optimization_worker.homepage_gallery import checkpoint
        from optimization_worker.tests.test_shein_research_terms import EXPECTED
        from optimization_worker.tests.test_term_search import TermSearchTests
        digest = self.bind(self.seal())
        packet = TermSearchTests()
        packet.setUp()
        self.addCleanup(packet.doCleanups)
        cfg = self.context['snapshot']['payload']['collection_config']
        with patch('optimization_worker.host_session.worker_records',
                   return_value=[dict(request_id=self.id, claim=self.claim)]):
            bridge = build_bridge(self.id, Mock(), self.store, 'unused', ledger_path_override=self.path)
            self.addCleanup(bridge.close)
            for index, text in enumerate(EXPECTED):
                step = bridge.handlers['search_next'](self.claim, {})
                self.assertEqual(step['query'], text)
                data = packet.packet(step, [[1]], 'end')
                data['batches'][0]['observation'].update(end=True, checkpoint=dict(
                    pagination_visible=True, last_card_visible=True))
                result = bridge.handlers['search_term_save'](self.claim, data)
                self.assertEqual(result['stage'], 'round_end')
                with self.db:
                    receipt = checkpoint(self.db, (self.id, digest, 1), EXPECTED, cfg, lambda: True)
                self.assertEqual(receipt['final'], index == 8)
                with self.store._db() as db:
                    record = self.store._get(db, self.id)
                    record['completed_homepage_gallery'] = dict(homepage_round=receipt)
                    self.store._put(db, record)
            self.assertEqual(self.db.execute('SELECT reason FROM home_collection_end').fetchone()[0],
                             'terms_exhausted')

    def test_changed_expansion_is_rejected_before_plan_binding(self):
        selection = self.seal()
        with self.store._db() as db:
            record = self.store._get(db, self.id)
            record['suggestion_selection']['search_tiers'][-1]['text'] = 'pink dress'
            self.store._put(db, record)
        with self.assertRaises(ValueError):
            self.bind(selection)

    def test_browser_failure_cannot_turn_into_empty_suggestions(self):
        from optimization_worker.home_suggestion_bootstrap import mark_suggestions_unavailable, seal_suggestion_plan
        mark_suggestions_unavailable(self.store, self.id, self.claim, 'browser_unavailable', fence=lambda: True)
        with self.assertRaises(ValueError):
            seal_suggestion_plan(self.store, self.id, self.claim, self.db, self.profile, fence=lambda: True)

    def test_plural_and_short_sleeve_are_real_suggestions(self):
        tiers = self.seal(observed=True)['search_tiers']
        self.assertEqual(tiers[1]['text'], 'button down maxi dresses')
        self.assertEqual(tiers[6]['source'], 'platform_suggestion')
        self.assertEqual(tiers[6]['position'], 2)

    def test_removed_observation_blocks_reentry_and_restore(self):
        from optimization_worker.home_suggestion_bootstrap import restore_home_suggestions, seal_suggestion_plan
        selection = self.seal(observed=True)
        self.db.execute('DELETE FROM home_suggestion_observations WHERE position=1')
        self.db.commit()
        with self.subTest(stage='seal'), self.assertRaises(ValueError):
            seal_suggestion_plan(self.store, self.id, self.claim, self.db, self.profile, fence=lambda: True)
        self.bind(selection)
        new_id = 'b'+self.id[1:]
        self.store.enqueue(new_id, 'research.bestseller', self.claim['payload'], self.context)
        with self.subTest(stage='restore'), self.assertRaises(ValueError):
            restore_home_suggestions(self.store, self.id, new_id, self.claim,
                                     dict(self.claim, lease_epoch=2), self.db, self.plan,
                                     authorize=lambda: True, fence=lambda: True)

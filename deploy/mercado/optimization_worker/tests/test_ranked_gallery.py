import os
import unittest
from unittest.mock import patch,Mock
import test_home_suggestion_bootstrap as bootstrap
import test_term_search
from test_visual_ranking import DRESS
from optimization_worker import ranked_gallery as rg
from optimization_worker import ranked_pool
from optimization_worker.research_result_candidates import gallery_candidates,result_without_gallery_skips


class Gallery(unittest.TestCase):
    def test_receipt_before_replacement(self):
        order=list('ABC')
        self.assertEqual(rg.route(order,2,dict(A='confirmed',B='unknown'))['stage'],'reconcile')
        self.assertEqual(rg.route(order,2,dict(A='confirmed',B='confirmed'))['stage'],'finished')
        self.assertEqual(rg.route(order,2,dict(A='confirmed',B='failed'))['identity'],'C')
        self.assertEqual(rg.route([],10,{})['stage'],'finished')
        self.assertEqual(rg.route(order,10,dict.fromkeys(order,'confirmed'))['success_ids'],order)

    def test_gallery_window(self):
        candidates=[dict(platform='shein-us',item_id=i) for i in 'ABC']
        pending=dict(result=dict(candidates=candidates,ranking_manifest=dict(k=2)),candidate_imports={'shein-us:A':{'state':'confirmed'}})
        self.assertEqual(gallery_candidates(pending),candidates[:2])
        pending['gallery_skips']=[dict(identity='shein-us:B',reason='retry_exhausted')]
        self.assertEqual(gallery_candidates(pending),candidates[::2])
        pending['candidate_imports']['shein-us:C']=dict(state='confirmed')
        result=result_without_gallery_skips(pending)
        self.assertEqual(result['status'],'complete')
        self.assertEqual(len(result['candidates']),2)

    def test_bridge_to_frozen_export(self):
        self.run_export(False)

    def test_bad_thumbnail_isolated(self):
        self.run_export(True)

    def run_export(self,bad):
        from optimization_worker.research_return_bridge import build_bridge
        from optimization_worker.collector_cli import bind_plan
        from optimization_worker.visual_candidate import VisualCandidate
        from optimization_worker.visual_v3_finalize import build_result,snapshot_evidence
        from optimization_worker.domain import validate_research_candidates,DomainError
        from optimization_worker.tests.test_shein_research_terms import EXPECTED
        import base64
        for mode in ['single','triple']:
            pilot=bootstrap.ShirtDressPilotTests()
            pilot.setUp()
            self.addCleanup(pilot.doCleanups)
            with patch('optimization_worker.collector_cli.bind_plan'):
                pilot.bind(pilot.seal())
            features=dict(DRESS,length='long')
            with patch.dict(os.environ,SHEIN_RANKED_SNAPSHOTS='5',SHEIN_RANKED_SORTS=mode,SHEIN_RANKED_BATCH="5" if bad else "1"):
                digest=bind_plan(pilot.store,pilot.id,pilot.claim,dict(pilot.plan,ranked_source=features))
            binding=pilot.store.inspect(pilot.id)['collector_plan']
            policy=binding['ranked_policy']
            key=pilot.id,digest,1
            packet=test_term_search.TermSearchTests()
            packet.setUp()
            self.addCleanup(packet.doCleanups)
            def fetch(source,*args,**kwargs):
                return b'invalid' if 'broken' in source else base64.b64decode(packet.jpeg)
            with patch('optimization_worker.host_session.worker_records',return_value=[dict(request_id=pilot.id,claim=pilot.claim)]),patch('optimization_worker.host_session.fence'),patch('optimization_worker.gallery_download.fetch_verified_source',side_effect=fetch):
                bridge=build_bridge(pilot.id,Mock(),pilot.store,'unused',ledger_path_override=pilot.path)
                bridge.save_directory=pilot.root
                self.addCleanup(bridge.close)
                def call(op,data=None):
                    return bridge.call(pilot.id,op,data or {})
                step=call('search_next')['step']
                for _ in range(len(EXPECTED)*len(policy['sorts'])):
                    data=packet.packet(step,[[12344,12345] if bad else [12345]],'end')
                    batch=data['batches'][0]
                    obs=batch['observation']
                    obs.update(end=True,checkpoint=dict(pagination_visible=True,last_card_visible=True))
                    for card in obs['observations']:
                        name='broken' if card['product_id']=='12344' else 'abc'
                        card.update(sales_text='1500 sold',thumbnail_url=f'https://img.ltwebstatic.com/{name}.jpg')
                    if mode=='triple':
                        import hashlib
                        batch['sort_proof']=dict(sort_code=step['sort_code'],sort_label=step['sort_label'],round_id=step['term_id'],
                          query=step['query'],page=1,refresh='initial',screenshot_sha=hashlib.sha256(base64.b64decode(batch['screenshot'])).hexdigest())
                    step=call('search_term_save',data)['step']
                    if step['stage']=='visual_batch':
                        group=call('visual_batch_next')['visual']
                        item=group['items'][0]
                        item.pop('path')
                        item.update(features=features,differences=[])
                        self.assertEqual(call('visual_batch_save',group)['visual']['accepted_ids'],['12345'])
                        step=call('search_next')['step']
                self.assertTrue(step['final'])
                stats=ranked_pool.ranking_progress(pilot.db,key)
                self.assertEqual((stats['unique_count'],stats['qualified_count'],stats['evaluated_count']),(2 if bad else 1,1,1))
                from optimization_worker.domain import visual_ranking
                self.assertTrue(visual_ranking.valid_progress(stats,policy['k']))
                self.assertFalse(visual_ranking.valid_progress(dict(stats,path='/tmp'),policy['k']))
                self.assertIsNone(stats['kth_visual'])
                self.assertEqual(stats['min_selected_visual'],1000000)
                if mode=='triple':
                    from scripts.report_ranked_dresses import round_stats
                    rounds=round_stats(pilot.db,key,{'12345'})
                    self.assertEqual(len(rounds),27)
                    self.assertEqual(rounds[1]['overlap'],{'popular':2 if bad else 1})
                    self.assertEqual(sum(r['imported'] for r in rounds),1)
                config=dict(binding['collection_config'],ranked_policy=policy)
                review=VisualCandidate(pilot.path,key,pilot.plan,config,pilot.claim)
                result=build_result(pilot.db,key,review.scope,pilot.plan,config,'2026-12-18T03:01:00+00:00',
                                    lambda name,sha:review.photo(pilot.store.files,name,sha))
                proof=snapshot_evidence(pilot.db,key,review.scope,pilot.plan,result,42,direct=True,homepage_rounds=True)
                self.assertEqual(len(proof['details']),1)
                from optimization_worker.tiered_search import continuous_progress
                continuous_progress(pilot.db,key,review.scope,0,9)
                self.assertEqual(result['candidates'][0]['ranking']['visual'],1000000)
                result['candidates'][0]['ranking']['total']+=1
                with self.assertRaises(DomainError):
                    validate_research_candidates(result)


class Budget(unittest.TestCase):
    def test_resume_requires_new_marker(self):
        from test_ranked_pool import setup,SCOPE,LIVE
        db=setup()
        self.addCleanup(db.close)
        state=ranked_pool.state(db,SCOPE)
        state.update(elapsed=1800,frozen=True)
        ranked_pool.put(db,SCOPE,state)
        self.assertTrue(rg.heartbeat(db,SCOPE,None,10,fence=LIVE))
        self.assertFalse(rg.heartbeat(db,SCOPE,1,99,fence=LIVE))
        self.assertTrue(rg.heartbeat(db,SCOPE,1,399,fence=LIVE))


class Integration(unittest.TestCase):
    def test_batch_socket(self):
        import tempfile
        from concurrent.futures import ThreadPoolExecutor
        from pathlib import Path
        from optimization_worker import research_bridge_socket as sock
        bridge=Mock(request_id='request')
        with tempfile.TemporaryDirectory(dir='/tmp') as root, ThreadPoolExecutor(1) as worker:
            path=Path(root)/'bridge'
            with sock.Server(path,bridge) as server:
                for op in ('visual_batch_save','visual_batch_next'):
                    response={'accepted':True,'visual':{'items':[]}}
                    bridge.call.return_value=response
                    served=worker.submit(server.serve_once)
                    self.assertEqual(sock.send(path,dict(operation=op,data={})),response)
                    self.assertTrue(served.result())
                message=dict(operation='submit_staged',data={'observed_at':'2026-12-19T00:00:00Z'})
                bridge.call.return_value={'accepted':True,'complete':True}
                served=worker.submit(server.serve_once)
                self.assertEqual(sock.send(path,message),bridge.call.return_value)
                self.assertTrue(served.result())
                served=worker.submit(server.serve_once)
                self.assertEqual(sock.send(path,dict(operation='search_next',data={})),{'accepted':False})
                self.assertTrue(served.result())
                bridge.call.side_effect=ValueError('profile code and value mapping mismatch')
                served=worker.submit(server.serve_once)
                reply=sock.send(path,dict(operation='seal_suggestions',data={'profile':{}}))
                self.assertEqual(reply['code'],'invalid_profile')
                self.assertTrue(served.result())

    def test_staged_terminal_receipt(self):
        from optimization_worker.research_return_bridge import ReturnBridge
        request='8b4f7606-7811-4070-925d-d21cc78f13f0'
        for result in (0, 1, None, {'complete':True}):
            bridge=ReturnBridge(request,lambda:{'task_type':'research.bestseller'},lambda:None,
                                {'submit_staged':lambda c,data:result})
            reply=bridge.call(request,'submit_staged',{'observed_at':'2026-12-19T00:00:00Z'})
            self.assertEqual(reply,{'accepted':True,'complete':True} if result=={'complete':True} else {'accepted':True})

    def test_cumulative_slot_check(self):
        from optimization_worker.domain import visual_ranking as vr
        a,b='shein-us:1','shein-us:2'
        manifest=dict(k=1,order=[[0]*5+['1'],[0]*5+['2']])
        self.assertTrue(vr.valid_slot(manifest,[],[],a))
        failed=[dict(identity=a,reason='retry_exhausted',attempts=['one','two'])]
        self.assertFalse(vr.valid_slot(manifest,[],[],b))
        self.assertFalse(vr.valid_slot(manifest,[a],failed,b))
        self.assertTrue(vr.valid_slot(manifest,[],failed,b))

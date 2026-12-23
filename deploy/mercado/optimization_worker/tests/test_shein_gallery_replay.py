"""Offline gallery resume and search handoff. Network calls replaced by local fixtures."""
import json
import os
import subprocess
import unittest
from unittest.mock import patch

from test_quick_gallery import GalleryCase
from optimization_worker.research_return_bridge import next_gallery_step


class Replay(GalleryCase):
    def seed(self, size=24):
        rows = [dict(self.candidate, item_id=str(i),url=f'https://us.shein.com/test-p-{i}.html')
                for i in range(100, 100+size)]
        p = self.record['collector_pending']
        p.update(result=dict(candidates=rows,ranking_manifest=dict(k=12)), candidate_import_v1=True,
                 gallery_manifests={}, candidate_uploads={}, candidate_imports={},
                 gallery_skips=[dict(identity=f'shein-us:{i}',reason='retry_exhausted') for i in range(108,116)])
        for i in range(100,108):
            pid = 'shein-us:'+str(i)
            p['gallery_manifests'][pid] = dict(images=['old']*(4 if i == 100 else 5))
            p['candidate_imports'][pid] = dict(state='confirmed',library_id=i)
            for n in range(len(p['gallery_manifests'][pid]['images'])):
                p['candidate_uploads'][pid+':'+str(n)] = dict(state='confirmed',artifact_id=str(i*10+n))
        self.assertEqual(len(p['candidate_uploads']),39)
        self.save()

    def test_resume(self):
        for mode in ('legacy','compact','worker'):
            with self.subTest(mode=mode), patch.dict(os.environ, OPTIMIZATION_SHEIN_GALLERY_MODE=mode):
                self.seed()
                self.replay(4)

    def test_pool_exhaustion(self):
        with patch.dict(os.environ, OPTIMIZATION_SHEIN_GALLERY_MODE='worker'):
            self.seed(17)
            self.replay(1)

    def replay(self, count, *, start=116, existing=8, fail=0):
        from optimization_worker.research_service import run_local_gallery
        auto = os.environ.get('OPTIMIZATION_SHEIN_GALLERY_MODE') == 'worker_auto'
        visits, new = [], []
        self.client.request.side_effect = lambda m,p,b: {k:b['failure'][k] for k in ('identity','attempt_id')}
        def send(store, request, claim, identity, *a, order, **kw):
            item = store.inspect(request)
            p = item['collector_pending']
            self.assertNotIn(identity+':'+str(order),p['candidate_uploads'])
            p['candidate_uploads'][identity+':'+str(order)] = dict(state='confirmed',artifact_id='42')
            if order == 4:
                p['candidate_imports'][identity] = dict(state='confirmed',library_id=int(identity.split(':')[1]))
                new.append(identity)
            with store._db() as db:
                store._put(db,item)
        def observe(public):
            visits.append(public['identity'])
            if len(visits) <= fail:
                for decision in ('retry','skipped'):
                    current = self.call()['binding']['gallery_step']
                    self.assertEqual(current['identity'],public['identity'])
                    reply = self.call('candidate_failure',identity=public['identity'],stage='gallery',
                                      code='gallery_not_available',attempt_id=current['attempt_id'])
                    self.assertEqual(reply['failure']['decision'],decision)
                return
            with self.store._db() as db:
                record = self.store._get(db,self.request)
                record['collector_pending']['gallery_manifests'][public['identity']] = dict(
                    variant='grey',images=['img'+str(i) for i in range(5)])
                self.store._put(db,record)
        if auto:
            from optimization_worker.interactive_dispatcher import Dispatcher
            def run(args,**kw):
                public = self.socket()['binding']['gallery_step']
                self.assertEqual(public['stage'],'manifest')
                observe(public)
                return subprocess.CompletedProcess(args,0)
            dispatcher = Dispatcher(self.tmp/'dispatch',self.store,runner=run,host_probe=lambda:True)
        with patch('optimization_worker.candidate_image_upload.send', side_effect=send) as uploads, \
             patch('optimization_worker.visual_candidate.VisualCandidate.reuse_first_photo', return_value=None), \
             patch('optimization_worker.gallery_download.fetch_gallery_original', return_value=b'png'), \
             patch('optimization_worker.candidate_image_upload.finish',side_effect=self.finish):
            self.bridge = self.reopen()
            for _ in range(100):
                step = next_gallery_step(self.store.inspect(self.request))
                if step['stage']=='complete':
                    break
                if auto:
                    if run_local_gallery(self.store,self.client,self.tmp/'journal',self.request):
                        continue
                    self.assertEqual(step['stage'],'manifest')
                    self.bridge = self.reopen()
                if step['stage']=='finish':
                    self.call('finish')
                    continue
                if auto:
                    self.assertEqual(dispatcher.tick(),'progress')
                    continue
                public = self.call()['binding']['gallery_step']
                if public['stage']=='manifest':
                    observe(public)
                elif public['stage']=='worker':
                    self.call('gallery_advance')
                else:
                    self.call('direct_gallery_image',identity=public['identity'],order=public['order'])
            self.assertEqual(uploads.call_count, count*5)
        self.assertEqual(new, ['shein-us:'+str(i) for i in range(start,start+count)])
        self.assertEqual(len(visits),count+fail)
        if auto:
            import sqlite3
            from contextlib import closing
            from optimization_worker.gallery_diagnostics import usage_summary
            with closing(sqlite3.connect(dispatcher.journal)) as db:
                stats = usage_summary(db,self.request,count)
                self.assertEqual(stats['gallery_launches'],count+fail)
        record = self.store.inspect(self.request)
        self.assertEqual(record['state'],'resolved')
        self.assertEqual(len(record['collector_pending']['candidate_imports']),existing+count)
        return record['collector_pending']

    def finish(self, store, request, *a, **kw):
        with store._db() as db:
            store._put(db,dict(store._get(db,request),state='resolved'))


class SearchToGallery(unittest.TestCase):
    @patch.dict(os.environ, OPTIMIZATION_SHEIN_GALLERY_MODE='worker')
    def test_signed_search_retry_and_manifest(self):
        self.signed_flow(False)

    def signed_flow(self, auto):
        from test_homepage_flow import Flow
        flow = Flow()
        self.addCleanup(flow.doCleanups)
        case = flow.quick_gallery_case()
        case.claim['lease_token'] = 'test'
        if auto:
            from optimization_worker.research_return_bridge import build_bridge
            case.bridge.close()
            case.bridge = build_bridge(case.id,case.client,case.store,'unused',ledger_path_override=case.path)
            self.addCleanup(case.bridge.close)
        case.client.request.side_effect = lambda m,p,b: {k:b['failure'][k] for k in ('identity','attempt_id')}
        def step():
            return case.bridge.call(case.id,'binding_status',{})['binding']['gallery_step']
        from optimization_worker.interactive_dispatcher import gallery_advanced
        rec = case.store.inspect(case.id)
        with patch('optimization_worker.ranked_pool.put', side_effect=AssertionError('status wrote state')):
            first = step()
        self.assertIn('attempt_id', first)
        failure = dict(identity=first['identity'],stage='gallery',code='gallery_not_available',
                       attempt_id=first['attempt_id'])
        self.assertEqual(case.bridge.call(case.id,'candidate_failure',failure)['failure']['decision'],'retry')
        retry = case.store.inspect(case.id)
        self.assertTrue(gallery_advanced(case.id,rec,retry))
        self.assertFalse(gallery_advanced(case.id,retry,retry))
        self.assertTrue(step()['gallery_retry'])
        winner = case.store.inspect(case.id)['collector_pending']['result']['candidates'][0]
        variant = json.dumps([winner['raw_url'],[],['Color: Black']])
        observation = dict(identity=first['identity'],detail_url=winner['raw_url'],variant=variant,
                           photos=[dict(order=0,thumbnail='https://img.ltwebstatic.com/thumbs/27.jpg',
                                        source='https://img.sheincdn.com/large/99.webp')])
        data = dict(identity=first['identity'],observation=observation)
        if auto:
            from optimization_worker.interactive_dispatcher import Dispatcher
            from optimization_worker.research_bridge_socket import send, _gallery_export
            from pathlib import Path
            def runner(args, **kw):
                self.assertIn('--gallery-export', kw['input'])
                sock = kw['env']['OPTIMIZATION_RETURN_SOCKET']
                folder = case.root/'Downloads'
                folder.mkdir()
                name = first['export_prefix']+'a'*32
                (folder/(name+'.json')).write_text('old')
                basename = name+' (1).json'
                (folder/basename).write_text(json.dumps(dict(operation='direct_gallery_manifest',data=data)))
                with patch.object(Path,'home',return_value=case.root):
                    self.assertTrue(send(sock,_gallery_export(sock,basename))['accepted'])
                raise subprocess.TimeoutExpired('test',1)
            root = str(case.root)
            dispatcher = Dispatcher(case.root/'dispatch', case.store, runner=runner, host_probe=lambda:True,
                bridge_factory=lambda request:build_bridge(request,case.client,case.store,'unused',
                                                            ledger_path_override=case.path),
                config=dict(home=root,cwd=root,computer_use_cwd=root))
            self.assertEqual(dispatcher.tick(),'progress')
        else:
            case.bridge.call(case.id,'direct_gallery_manifest',data)
        self.assertEqual(step()['stage'],'worker')
        self.assertTrue(gallery_advanced(case.id,retry,case.store.inspect(case.id)))
        with self.assertRaises(ValueError):
            case.bridge.call(case.id,'candidate_failure',failure)
        # Only network boundaries are simulated. Use the real upload, readback,
        # ordered gallery, signed ranking and import code.
        from test_candidate_image_upload import png
        from optimization_worker.domain import canonical_hash
        case.client.recover_research_candidate.return_value = None
        def accept(claim, req, data):
            return dict(identity=first['identity'], library_id=17, payload_hash=canonical_hash(data),
                        gallery_evidence_sha256=canonical_hash(data['gallery_evidence']))
        case.client.import_research_candidate.side_effect = accept
        with patch('optimization_worker.gallery_download.fetch_gallery_original', return_value=png('red')), \
             patch('optimization_worker.ranked_import.exhausted',return_value=False):
            if auto:
                from optimization_worker.research_service import run_local_gallery
                with self.assertRaises(ValueError):
                    case.bridge.call(case.id,'gallery_advance',{})
                target = case.root/'collector-bindings.sqlite'
                if target != case.path:
                    target.symlink_to(case.path)
                self.assertTrue(run_local_gallery(case.store,case.client,case.root/'journal',case.id))
                self.assertFalse(run_local_gallery(case.store,case.client,case.root/'journal',case.id))
            else:
                reply = case.bridge.call(case.id,'gallery_advance',{})
                self.assertEqual(reply['gallery']['stage'],'complete')
        self.assertEqual(case.client.import_research_candidate.call_count,1)
        self.assertEqual(case.store.inspect(case.id)['result']['homepage_gallery_counts']['imported'],1)

    @patch.dict(os.environ, OPTIMIZATION_SHEIN_GALLERY_MODE='worker')
    def test_transfer_failure_intent(self):
        from test_homepage_flow import Flow
        from optimization_worker import frozen_gallery
        flow=Flow()
        self.addCleanup(flow.doCleanups)
        case=flow.quick_gallery_case()
        case.claim['lease_token']='test'
        step = case.bridge.call(case.id,'binding_status',{})['binding']['gallery_step']
        case.client.request.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            case.bridge.call(case.id,'candidate_failure',dict(identity=step['identity'],stage='gallery',
                code='gallery_not_available',attempt_id=step['attempt_id']))
        original=case.store.inspect(case.id)
        cp=dict(frozen_gallery.describe(original),confirmed=[],skips=[],next=step['identity'])
        for attempts in ([step['attempt_id']],[]):
            cp['failures']={step['identity']:attempts}
            pending,_=frozen_gallery.compose(original,[original],cp)
            self.assertNotIn('gallery_failure_intent',pending)
            self.assertEqual([f['attempt_id'] for f in pending['gallery_failures'][step['identity']]],attempts)

    @patch.dict(os.environ, OPTIMIZATION_SHEIN_GALLERY_MODE='worker')
    def test_signed_skip_handoff(self):
        from test_homepage_flow import Flow
        from optimization_worker.interactive_dispatcher import gallery_advanced
        flow = Flow()
        self.addCleanup(flow.doCleanups)
        case = flow.quick_gallery_case()
        case.claim['lease_token'] = 'test'
        case.client.request.side_effect = lambda m,p,b: {k:b['failure'][k] for k in ('identity','attempt_id')}
        initial = case.store.inspect(case.id)
        def step():
            return case.bridge.call(case.id,'binding_status',{})['binding']['gallery_step']
        first = step()['identity']
        for decision in ('retry', 'skipped'):
            previous = case.store.inspect(case.id)
            current = step()
            self.assertEqual(current['identity'], first)
            failure = dict(identity=first,stage='gallery',code='gallery_not_available',
                           attempt_id=current['attempt_id'])
            self.assertEqual(case.bridge.call(case.id,'candidate_failure',failure)['failure']['decision'],decision)
            self.assertTrue(gallery_advanced(case.id,previous,case.store.inspect(case.id)))
        self.assertEqual(step()['identity'], 'shein-us:12347')
        self.assertTrue(gallery_advanced(case.id,initial,case.store.inspect(case.id)))


class AutoReplay(unittest.TestCase):
    @patch.dict(os.environ, OPTIMIZATION_SHEIN_GALLERY_MODE='worker_auto')
    def test_signed_search_to_last_import(self):
        SearchToGallery.signed_flow(self, True)

    def fixture(self, size, resume):
        case = Replay()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.record['payload'] = {}
        case.seed(size)
        p = case.record['collector_pending']
        p['result'].update(ranking_manifest=dict(k=15,proof_version=2),evidence=[dict(source='archive')])
        p['gallery_skips'] = p['gallery_skips'][:5] if resume else []
        if resume:
            pid='shein-us:100'
            for n in range(4,10):
                p['gallery_manifests'][pid]['images'].append('old')
                p['candidate_uploads'][pid+':'+str(n)] = dict(state='confirmed',artifact_id=str(1000+n))
            self.assertEqual(len(p['candidate_uploads']),45)
        else:
            for k in ('gallery_manifests','candidate_uploads','candidate_imports'):
                p[k]={}
        case.save()
        return case

    def test_970_resume(self):
        case = self.fixture(30,True)
        with patch.dict(os.environ, OPTIMIZATION_SHEIN_GALLERY_MODE='worker_auto'):
            p = case.replay(7,start=113)
            self.assertEqual(len(p['candidate_uploads']),80)

    def test_exhaustion(self):
        case = self.fixture(14,True)
        with patch.dict(os.environ, OPTIMIZATION_SHEIN_GALLERY_MODE='worker_auto'):
            case.replay(1,start=113)

    def test_five_skips_then_fifteen_successes(self):
        results = []
        for mode in ('worker','worker_auto'):
            case = self.fixture(30,False)
            with patch.dict(os.environ, OPTIMIZATION_SHEIN_GALLERY_MODE=mode):
                p = case.replay(15,start=105,existing=0,fail=5)
                self.assertEqual(len(p['gallery_skips']),5)
                self.assertEqual(case.client.request.call_count,10)
                results.append((p['gallery_manifests'],p['candidate_imports'],p['candidate_uploads']))
        self.assertEqual(*results)

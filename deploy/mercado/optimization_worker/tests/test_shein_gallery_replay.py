"""Offline gallery resume and search handoff. Network calls replaced by local fixtures."""
import json
import os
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

    def replay(self, count):
        new = []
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
        with patch('optimization_worker.candidate_image_upload.send', side_effect=send) as uploads, \
             patch('optimization_worker.visual_candidate.VisualCandidate.reuse_first_photo', return_value=None), \
             patch('optimization_worker.gallery_download.fetch_gallery_original', return_value=b'png'), \
             patch('optimization_worker.candidate_image_upload.finish',side_effect=self.finish):
            self.bridge = self.reopen()
            for _ in range(40):
                step = next_gallery_step(self.store.inspect(self.request))
                if step['stage']=='complete':
                    break
                if step['stage']=='finish':
                    self.call('finish')
                    continue
                public = self.call()['binding']['gallery_step']
                if public['stage']=='manifest':
                    with self.store._db() as db:
                        record = self.store._get(db,self.request)
                        record['collector_pending']['gallery_manifests'][public['identity']] = dict(
                            variant='grey',images=['img'+str(i) for i in range(5)])
                        self.store._put(db,record)
                elif public['stage']=='worker':
                    self.call('gallery_advance')
                else:
                    self.call('direct_gallery_image',identity=public['identity'],order=public['order'])
            self.assertEqual(uploads.call_count, count*5)
        self.assertEqual(new, ['shein-us:'+str(i) for i in range(116,116+count)])
        record = self.store.inspect(self.request)
        self.assertEqual(record['state'],'resolved')
        self.assertEqual(len(record['collector_pending']['candidate_imports']),8+count)

    def finish(self, store, request, *a, **kw):
        with store._db() as db:
            store._put(db,dict(store._get(db,request),state='resolved'))


class SearchToGallery(unittest.TestCase):
    @patch.dict(os.environ, OPTIMIZATION_SHEIN_GALLERY_MODE='worker')
    def test_signed_search_retry_and_manifest(self):
        from test_homepage_flow import Flow
        flow = Flow()
        self.addCleanup(flow.doCleanups)
        case = flow.quick_gallery_case()
        case.claim['lease_token'] = 'test'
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
        case.bridge.call(case.id,'direct_gallery_manifest',dict(identity=first['identity'],observation=observation))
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

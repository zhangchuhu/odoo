import os
from unittest.mock import patch
from test_quick_gallery import GalleryCase, quick
from optimization_worker.direct_collection_mode import gallery_mode
from optimization_worker.frozen_gallery import local_only
from optimization_worker.interactive_dispatcher import research_prompt

AUTO = 'worker_auto'
KEY = 'OPTIMIZATION_SHEIN_GALLERY_MODE'


class AutoCase(GalleryCase):
    mode = AUTO

    def setUp(self):
        super().setUp()
        self.pending = self.record['collector_pending']
        self.pending.update(candidate_import_v1=True)
        self.pending['result']['ranking_manifest'] = {'k': 1}
        self.save()
        self.bridge.close()
        self.bridge = self.reopen()


class AutoRouting(AutoCase):
    def test_mode_matrix(self):
        for mode in ('legacy', 'compact', 'worker', AUTO, 'invalid'):
            with patch.dict(os.environ, {KEY: mode}):
                self.assertEqual(gallery_mode(self.record), mode if mode != 'invalid' else 'legacy')
        for change in ({'selection_mode':'visual'}, {'platform':'mercado-libre-mx'}):
            other = quick()
            payload = other['context']['snapshot']['payload']
            payload['homepage_selection' if 'selection_mode' in change else 'collection_config'].update(change)
            self.assertEqual(gallery_mode(other),'legacy')
        self.pending.pop('candidate_import_v1')
        self.assertEqual(gallery_mode(self.record),'worker')

    def test_local_before_probe(self):
        self.assertFalse(local_only(self.record))
        self.pending['gallery_manifests'] = {self.identity:dict(images=['source'])}
        self.assertTrue(local_only(self.record))
        self.save()
        self.assertEqual(self.socket()['binding']['gallery_step']['stage'],'worker')
        self.pending['candidate_uploads'] = {self.identity+':0':dict(state='unknown')}
        self.assertTrue(local_only(self.record))
        self.pending.pop('gallery_manifests')
        self.pending.pop('candidate_uploads')
        self.pending['gallery_failure_intent'] = dict(identity=self.identity)
        self.assertTrue(local_only(self.record))


class AutoHandoff(AutoCase):
    def setUp(self):
        from optimization_worker import host_session
        self.original_records = host_session.worker_records
        self.original_fence = host_session.fence
        super().setUp()

    def test_search_seal_then_exit(self):
        for rounds in (False,True):
            action = dict(quick(), state='prepared', action='browse_research')
            action['context']['snapshot']['payload']['collection_config']['homepage_rounds'] = rounds
            prompt = research_prompt(action)
            self.assertIn('round_submission=gallery',prompt)
            self.assertNotIn('导出图库清单',prompt)

    def test_manifest_ack_then_exit(self):
        prompts = [research_prompt(quick(n)) for n in (0,8,100)]
        self.assertEqual(len(set(prompts)),1)
        self.assertLessEqual(len(prompts[0]),4000)
        self.assertIn('清单确认后立即结束',prompts[0])
        self.assertIn('--attempt-id', prompts[0])
        for op in ('gallery_advance','direct_gallery_image','HISTORY','调用 finish'):
            self.assertNotIn(op,prompts[0])

    def test_socket_cannot_force_advance(self):
        self.pending['gallery_manifests'] = {self.identity:dict(images=['source'],variant='blue')}
        self.save()
        with patch('optimization_worker.gallery_executor.advance_gallery_step',return_value={'stage':'worker'}) as advance:
            self.assertFalse(self.socket('gallery_advance')['accepted'])
            advance.assert_not_called()

    def test_lost_ack_after_commit(self):
        import json
        from test_homepage_flow import Flow
        from optimization_worker.research_return_bridge import build_bridge
        from optimization_worker.interactive_dispatcher import gallery_advanced
        flow = Flow()
        self.addCleanup(flow.doCleanups)
        with patch('optimization_worker.host_session.worker_records', self.original_records), \
             patch('optimization_worker.host_session.fence', self.original_fence):
            case = flow.quick_gallery_case()
            case.claim['lease_token'] = 'test'
            first = case.store.inspect(case.id)
            winner = first['collector_pending']['result']['candidates'][0]
            ident = 'shein-us:'+winner['item_id']
            variant = json.dumps([winner['raw_url'],[],['Color: Black']])
            photo = dict(order=0,thumbnail='https://img.ltwebstatic.com/thumbs/27.jpg',
                         source='https://img.sheincdn.com/large/99.webp')
            data = dict(identity=ident,observation=dict(identity=ident,detail_url=winner['raw_url'],
                                                    variant=variant,photos=[photo]))
            with self.assertRaises(ValueError):
                case.bridge.call(case.id,'direct_gallery_manifest',data)
            bridge = build_bridge(case.id,case.client,case.store,'unused',ledger_path_override=case.path)
            self.addCleanup(bridge.close)
            bridge.call(case.id,'direct_gallery_manifest',data)
            self.assertTrue(gallery_advanced(case.id,first,case.store.inspect(case.id)))
            with self.assertRaises(ValueError):
                bridge.call(case.id,'gallery_advance',{})

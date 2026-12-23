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

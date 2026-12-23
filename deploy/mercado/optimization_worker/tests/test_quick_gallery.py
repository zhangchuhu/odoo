import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_interactive_dispatcher import Store, Dispatcher
from optimization_worker.interactive_dispatcher import research_prompt


def quick(history=0):
    payload = dict(collection_mode='card-only-v1',
                   collection_config=dict(platform='shein-us', strategy='shein-home-v1'),
                   homepage_selection=dict(selection_mode='text_sales'),
                   source_image_artifact_ids=[1])
    return dict(task_type='research.bestseller', request_id='r1',
                state='candidate_images_pending', action='collect_candidate_images',
                context={'snapshot': {'payload': payload}, 'artifacts': {'1': {'secret': 'HISTORY'}}},
                image_paths={'1': '/missing-HISTORY.webp'}, input_digests={},
                candidates=['HISTORY'] * 24, gallery_manifests={'HISTORY': ['item'] * history},
                candidate_uploads={'HISTORY': ['img'] * (39 if history == 8 else history * 5)})


class Startup(unittest.TestCase):
    @patch.dict(os.environ, OPTIMIZATION_SHEIN_GALLERY_MODE='compact')
    def test_constant_prompt(self):
        prompts = [research_prompt(quick(n)) for n in (0, 8, 100)]
        self.assertNotIn('HISTORY', prompts[1])
        self.assertEqual(len(set(prompts)), 1)
        self.assertLessEqual(len(prompts[0]), 4000)
        self.assertIn('binding_status', prompts[0])

    @patch.dict(os.environ, OPTIMIZATION_SHEIN_GALLERY_MODE='compact')
    def test_no_attachment_or_copy(self):
        class Bridge:
            request_id = 'r1'
        store = Store()
        store.action = quick(8)
        seen = []
        def run(args, **kw):
            seen.append(kw['input'])
            self.assertNotIn('--image', args)
            self.assertNotIn('HISTORY', kw['input'])
            self.assertFalse(list(Path(kw['env']['TMPDIR']).glob('source-*')))
            store.action['state'] = 'resolved'
            return subprocess.CompletedProcess(args, 0)
        with tempfile.TemporaryDirectory() as tmp:
            d = Dispatcher(Path(tmp)/'journal', store, runner=run, host_probe=lambda: True,
                           bridge_factory=lambda request: Bridge(), config=dict(home=tmp, cwd=tmp, computer_use_cwd=tmp))
            d.tick()
            self.assertEqual(len(seen), 1)

    @patch.dict(os.environ, OPTIMIZATION_SHEIN_GALLERY_MODE='compact')
    def test_other_flows_unchanged(self):
        for change in ('visual', 'mercado', 'legacy', 'search'):
            record = quick(8)
            payload = record['context']['snapshot']['payload']
            if change == 'visual':
                payload['homepage_selection'] = {}
            elif change == 'mercado':
                payload['collection_config'].update(platform='mercado-libre-mx', strategy='card-home-v4')
            elif change == 'legacy':
                payload['collection_mode'] = 'shein-codex-v1'
            else:
                record.update(action='browse_research', state='prepared')
            self.assertIn('HISTORY', research_prompt(record))

    @patch.dict(os.environ, OPTIMIZATION_SHEIN_GALLERY_MODE='worker')
    def test_store_does_not_reopen_source_for_gallery(self):
        from optimization_worker.host_session import SessionStore
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp)/'store', 'test')
            item = quick()
            item.update(images=item['image_paths'], payload={}, collector_pending={'result': {'candidates': []}})
            with store._db() as db:
                store._put(db, item)
            self.assertEqual(store.next()['image_paths'], {})
            with store._db() as db:
                store._put(db, dict(item, state='prepared'))
            with self.assertRaises(FileNotFoundError):
                store.next()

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


class GalleryCase(unittest.TestCase):
    mode = 'compact'
    request = '8b4f7606-7811-4070-925d-d21cc78f13f0'
    identity = 'shein-us:123'

    def setUp(self):
        from unittest.mock import Mock
        from optimization_worker.host_session import SessionStore
        from optimization_worker.domain import canonical_hash
        self.enterContext(patch.dict(os.environ, OPTIMIZATION_SHEIN_GALLERY_MODE=self.mode))
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.client = Mock(research_ledger_enabled=False)
        self.store = SessionStore(self.tmp/'host', 'session')
        self.claim = dict(company_id=1, snapshot_id=2, input_hash='hash', lease_epoch=1,
                          task_type='research.bestseller', id=3, lease_token='token')
        plan = dict(request_id=self.request, company_id=1, snapshot_id=2, input_hash='hash',
                    plan=dict(platform='shein-us', strategy='shein-home-v1'))
        plan['digest'] = canonical_hash(plan)
        self.candidate = dict(platform='shein-us', item_id='123', url='https://us.shein.com/dress-p-123.html')
        self.record = dict(quick(), request_id=self.request, collector_plan=plan,
                           collector_pending=dict(result=dict(candidates=[self.candidate])))
        self.save()
        row = dict(request_id=self.request, claim=self.claim)
        self.enterContext(patch('optimization_worker.host_session.worker_records', return_value=[row]))
        self.fence = self.enterContext(patch('optimization_worker.host_session.fence'))
        self.bridge = self.reopen()

    def reopen(self):
        from optimization_worker.research_return_bridge import build_bridge
        bridge = build_bridge(self.request, self.client, self.store, self.tmp/'journal',
                              ledger_path_override=self.tmp/'ledger')
        self.addCleanup(bridge.close)
        return bridge

    def save(self):
        with self.store._db() as db:
            self.store._put(db, self.record)

    def call(self, op='binding_status', **data):
        return self.bridge.call(self.request, op, data)

    def socket(self, op='binding_status', **data):
        import threading
        from optimization_worker.research_bridge_socket import Server, send
        with Server(self.tmp/'s', self.bridge) as server:
            thread = threading.Thread(target=server.serve_once)
            thread.start()
            try:
                return send(server.path, dict(operation=op, data=data))
            finally:
                thread.join(3)


class PublicSteps(GalleryCase):
    def test_private_sources_and_history_stay_local(self):
        result = self.socket()
        self.assertEqual(set(result), {'accepted', 'binding'})
        step = result['binding']['gallery_step']
        self.assertEqual(set(step), {'stage','identity','gallery_url','export_prefix'})
        self.assertTrue(step['gallery_url'].endswith('#codex-gallery=123'))
        pending = self.record['collector_pending']
        pending['gallery_manifests'] = {self.identity: {'images': ['PRIVATE']}}
        self.save()
        for stage in ['image', 'reconcile_image']:
            for _ in range(2):
                self.assertEqual(self.socket()['binding']['gallery_step'],
                                 dict(stage=stage, identity=self.identity, order=0))
            self.assertEqual(self.store.inspect(self.request), self.record)
            pending['candidate_uploads'] = {self.identity+':0': {'state': 'unknown'}}
            self.save()

    def test_invalid_identity_or_scope_rejected_before_read(self):
        for identity in ('shein-us:999', self.identity):
            if identity == self.identity:
                self.claim['company_id'] += 1
            with self.assertRaises(ValueError):
                self.call('direct_gallery_manifest', identity=identity, observation={})
        self.assertEqual(self.store.inspect(self.request), self.record)
        self.client.request.assert_not_called()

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


class Attempts(GalleryCase):
    mode = 'worker'

    def setUp(self):
        super().setUp()
        self.record['collector_pending']['result'].update(
            ranking_manifest=dict(k=1, proof_version=2), evidence=[dict(source='archive')],
            candidates=[self.candidate, dict(self.candidate, item_id='456',url='https://us.shein.com/test-p-456.html')])
        self.save()
        self.client.request.side_effect = self.ack

    def ack(self, method, path, payload):
        self.assertTrue(path.endswith('/homepage-failure'))
        return {k:payload['failure'][k] for k in ('identity','attempt_id')}

    def step(self):
        return self.socket()['binding']['gallery_step']

    def fail_item(self, attempt):
        return self.socket('candidate_failure', identity=self.identity, stage='gallery',
                           code='gallery_not_available', attempt_id=attempt)

    def test_unique_read_retry_then_skip(self):
        first = self.step()['attempt_id']
        self.assertEqual(self.step()['attempt_id'], first)
        self.assertFalse(self.fail_item('a'*32)['accepted'])
        self.assertFalse(self.socket('candidate_failure', identity=self.identity,
                                    stage='gallery',code='gallery_not_available')['accepted'])
        self.assertEqual(self.fail_item(first)['failure']['decision'],'retry')
        self.assertTrue(self.step()['gallery_retry'])
        self.assertEqual(self.fail_item(first)['failure']['decision'],'retry')
        self.assertEqual(self.client.request.call_count, 1)
        second = self.step()['attempt_id']
        self.assertNotEqual(first, second)
        self.assertEqual(self.fail_item(second)['failure']['decision'],'skipped')
        self.assertEqual(self.step()['identity'], 'shein-us:456')
        self.assertFalse(self.fail_item(first)['accepted'])
        self.assertEqual(self.client.request.call_count, 2)

    def test_lost_ack_reuses_pending_id(self):
        first = self.step()['attempt_id']
        self.client.request.side_effect = TimeoutError()
        self.assertFalse(self.fail_item(first)['accepted'])
        self.bridge = self.reopen()
        self.client.request.side_effect = self.ack
        self.assertEqual(self.step()['stage'], 'worker')
        self.assertEqual(self.call('gallery_advance')['gallery']['stage'], 'manifest')
        self.assertEqual([c.args[2]['failure']['attempt_id'] for c in self.client.request.call_args_list],
                         [first, first])
        self.assertTrue(self.step()['gallery_retry'])
        self.assertNotEqual(self.step()['attempt_id'], first)

    def test_worker_prompt_stays_in_session(self):
        for action in (quick(), dict(quick(), state='prepared', action='browse_research')):
            prompt = research_prompt(action)
            self.assertIn('--attempt-id',prompt)
            self.assertNotIn('结束本次调用',prompt)

    def test_sixteen_bounded_failures_one_bridge(self):
        pending = self.record['collector_pending']
        pending['result']['ranking_manifest']['k'] = 12
        pending['result']['candidates'] = [dict(self.candidate,item_id=str(i),
            url=f'https://us.shein.com/test-p-{i}.html') for i in range(100,124)]
        self.save()
        original = self.bridge
        for n in range(100,108):
            self.identity = 'shein-us:'+str(n)
            for decision in ('retry','skipped'):
                s = self.step()
                self.assertEqual(s['identity'],self.identity)
                self.assertEqual(self.fail_item(s['attempt_id'])['failure']['decision'],decision)
        self.assertIs(self.bridge,original)
        self.assertEqual(self.step()['identity'],'shein-us:108')
        self.assertEqual(self.client.request.call_count,16)

    def test_worker_does_not_accept_manual_image_or_manifest(self):
        for op, data in [('image_saved',dict(identity=self.identity, order=0)),
                         ('manifest',dict(identity=self.identity, manifest={}, screenshot=b'abc'))]:
            with self.assertRaisesRegex(ValueError, 'Worker'):
                self.call(op, **data)


class Metrics(unittest.TestCase):
    @patch.dict(os.environ, OPTIMIZATION_SHEIN_GALLERY_MODE='worker')
    def test_usage_is_bounded_and_cached_not_counted_twice(self):
        self.check_usage('worker')

    @patch.dict(os.environ, OPTIMIZATION_SHEIN_GALLERY_MODE='worker_auto')
    def test_auto_does_not_leak_to_child(self):
        self.check_usage('worker_auto')

    def check_usage(self, mode):
        import sqlite3
        from contextlib import closing
        class Bridge:
            request_id = 'r1'
        store = Store()
        store.action = quick(8)
        def run(args, **kw):
            self.assertNotIn('OPTIMIZATION_SHEIN_GALLERY_MODE',kw['env'])
            self.assertLess(len(kw['input']),4000)
            kw['stdout'].write(b'{"type":"turn.completed","usage":{"input_tokens":100,"cached_input_tokens":80,"output_tokens":10,"text":"SECRET"}}\n')
            store.action['state']='resolved'
            return subprocess.CompletedProcess(args,0)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'journal'
            d = Dispatcher(path, store, runner=run, host_probe=lambda:True,
                           bridge_factory=lambda request: Bridge(), config=dict(home=tmp,cwd=tmp,computer_use_cwd=tmp))
            self.assertEqual(d.tick(),'progress')
            with closing(sqlite3.connect(path)) as db:
                rows = db.execute('SELECT stage,code FROM invocation_telemetry').fetchall()
                self.assertIn(('gallery_mode',mode),rows)
                self.assertIn(('usage_tokens','100:80:10'),rows)
                self.assertNotIn('SECRET',str(rows))
                from optimization_worker.gallery_diagnostics import usage_summary
                self.assertEqual(usage_summary(db,'r1',2)['tokens_per_item'],55)


class FinalStatus(GalleryCase):
    def test_terminal_status_is_small(self):
        for state, stage in [('resolved','complete'),('waiting','paused'),('unknown','paused')]:
            self.record.update(state=state,reason='page_unreadable')
            self.save()
            status = self.call()['binding']
            self.assertEqual(set(status), {'gallery_step','anchor_required'})
            self.assertEqual(status['gallery_step']['stage'],stage)

    def test_usage_after_interruption(self):
        import sqlite3
        from contextlib import closing
        from optimization_worker.gallery_diagnostics import usage_summary
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE invocation_telemetry(id INTEGER PRIMARY KEY, request_id,stage,code)')
            for stage, code in [('process','started'),('process','timeout'),('process','started'),
                                ('codex_event','turn_completed'),('usage_tokens','20:15:10'),('process','ok')]:
                db.execute('INSERT INTO invocation_telemetry(request_id,stage,code) VALUES(?,?,?)',(self.request,stage,code))
            self.assertIsNone(usage_summary(db,self.request,2)['tokens_per_item'])

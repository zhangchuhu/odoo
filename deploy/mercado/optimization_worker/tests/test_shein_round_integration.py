from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from PIL import Image

from optimization_worker import research_bridge_socket as sock
from optimization_worker.interactive_dispatcher import direct_collection_prompt
from optimization_worker.research_return_bridge import next_gallery_step
from test_shein_round_submit import round_case


class RoundIntegration(unittest.TestCase):
    def test_step_controls_dispatch(self):
        for full in (True, False):
            config = dict(platform='shein-us', homepage_rounds=True, full_homepage=full)
            payload = dict(collection_mode='card-only-v1', collection_config=config)
            prompt = direct_collection_prompt(dict(context=dict(snapshot=dict(payload=payload))))
            for key in ('round_submission', 'continue', 'complete', 'blocked', 'reconcile', 'gallery'):
                self.assertIn(key, prompt)
            self.assertNotIn('立即 submit_staged', prompt)
            config['platform'] = 'mercado-libre-mx'
            self.assertNotIn('round_submission', direct_collection_prompt(dict(context=dict(snapshot=dict(payload=payload)))))

    def test_v5_rechecks_window_after_timeout(self):
        payload = dict(collection_mode='card-only-v1', search_group_schema=5,
                       collection_config=dict(platform='shein-us', homepage_rounds=True, full_homepage=True))
        action = dict(context=dict(snapshot=dict(payload=payload)))
        for value in ('普通窗口', 'timeout_ms', '超时后先', '政策拒绝', '不得重复点击'):
            self.assertIn(value, direct_collection_prompt(action))
        payload.pop('search_group_schema')
        self.assertNotIn('超时后先检查上一步', direct_collection_prompt(action))

    def test_socket_preserves_terminal_receipt(self):
        case = round_case(self)
        with tempfile.TemporaryDirectory(dir='/tmp') as root, ThreadPoolExecutor(1) as worker:
            path = Path(root)/'bridge'
            with sock.Server(path, case.bridge) as server:
                def send(operation, **data):
                    served = worker.submit(server.serve_once)
                    result = sock.send(path, dict(operation=operation, data=data))
                    self.assertTrue(served.result())
                    return result
                self.assertFalse(send('search_next', round_submission='complete')['accepted'])
                for i in range(4):
                    step = send('search_next')['step']
                    result = send('search_term_save', **case.page(step))['step']
                    self.assertEqual(result['receipt'], dict(term_id=step['term_id'], confirmed=1, terminal=True))
                    self.assertEqual(result['round_submission'], 'complete' if i == 3 else 'continue')
                with patch.object(case.bridge, 'call', return_value=dict(accepted=True, step=dict(stage='round_end', round_submission='other'))):
                    self.assertFalse(send('search_next')['accepted'])

    def test_closed_gate(self):
        case = round_case(self, gate='off')
        self.assertNotIn('round_submission', case.step('search_term_save', case.page(case.step())))
        self.assertFalse(case.client.create_research_artifact.called)
        reply = case.bridge.call(case.id, 'submit_staged', dict(observed_at=datetime.now(timezone.utc).isoformat()))
        self.assertTrue(reply['accepted'])
        self.assertEqual(case.step()['query_index'], 1)

    def test_slow_receipt(self):
        case = round_case(self)
        events = {}
        def trace(index, name):
            events[index, name] = time.monotonic()
            if name == 'upload_start':
                raise OSError
        case.bridge.on_round_event = trace
        upload = case.client.create_research_artifact.side_effect
        def slow(*args, **kwargs):
            time.sleep(.05)
            return upload(*args, **kwargs)
        case.client.create_research_artifact.side_effect = slow
        self.assertEqual(case.step('search_term_save', case.page(case.step()))['round_submission'], 'continue')
        self.assertEqual(list(events), [(0, key) for key in (
            'round_ready', 'submit_start', 'upload_start', 'receipt_confirmed', 'round_outcome_continue')])
        self.assertGreaterEqual(events[0,'receipt_confirmed'] - events[0,'upload_start'], .05)
        self.assertLess(events[0,'submit_start'] - events[0,'round_ready'], .05)
        self.assertEqual(case.client.create_research_artifact.call_count, 1)

    def test_853_shape(self):
        case = round_case(self, limit=1)
        case.bridge.save_directory = str(case.root)
        raw = io.BytesIO()
        Image.new('RGB', (500,650)).save(raw, 'JPEG')
        with patch('optimization_worker.gallery_download.fetch_verified_source', return_value=raw.getvalue()):
            step = case.step('search_term_save', case.page(case.step(), 5000))
            self.assertEqual(step['stage'], 'visual')
            status = case.bridge.call(case.id,'visual_candidate_status',{})['visual']
            verdict = dict(submission_id='card-photo-test', receipts=[status['images'][0]['receipt']],
                           candidate_primary=case.plan['design_profile']['primary'], secondary=[],
                           styles=[], occasions=[], features=['button front'])
            saved = case.bridge.call(case.id, 'submit_visual_verdict', verdict)
            self.assertEqual(saved['visual']['status'], 'qualified')
            result = case.step()
        self.assertEqual(result['round_submission'], 'gallery')
        self.assertEqual(case.client.create_research_artifact.call_count, 1)
        from optimization_worker.domain import canonical_hash
        from optimization_worker.search_term_metrics import live_groups
        record = case.store.inspect(case.id)
        step = next_gallery_step(record)
        self.assertEqual(step['stage'], 'manifest')
        identity, url = step['identity'], step['detail_url']
        photos = []
        for i in range(7):
            prefix = 'https://img.ltwebstatic.com/abc' + (str(i) if i else '')
            photos.append(dict(order=i, source=prefix+'.jpg', thumbnail=prefix+'_thumbnail_100x.webp'))
        observation = dict(identity=identity, detail_url=url, variant=json.dumps([url, [], ['Color: Black']]), photos=photos)
        case.bridge.call(case.id, 'direct_gallery_manifest', dict(identity=identity, observation=observation))
        case.client.recover_research_candidate.return_value = None
        case.client.import_research_candidate.side_effect = lambda c, r, payload: dict(
            identity=identity, library_id=12, payload_hash=canonical_hash(payload),
            gallery_evidence_sha256=canonical_hash(payload['gallery_evidence']))
        for i in range(7):
            raw = io.BytesIO()
            Image.new('RGB', (700,900), (30*i,20,10)).save(raw, 'JPEG')
            with patch('optimization_worker.gallery_download.fetch_gallery_original', return_value=raw.getvalue()):
                case.bridge.call(case.id, 'direct_gallery_image', dict(identity=identity, order=i))
        self.assertEqual(next_gallery_step(case.store.inspect(case.id))['stage'], 'finish')
        case.bridge.call(case.id, 'finish', {})
        final = case.store.inspect(case.id)
        self.assertEqual(final['state'], 'resolved')
        self.assertEqual(final['homepage_gallery_counts'], dict(selected=1, imported=1, failed=0, pending=0))
        self.assertEqual(len(final['result']['candidates'][0]['images']), 7)
        case.client.import_research_candidate.assert_called_once()
        scope = (case.id, record['collector_plan']['digest'], case.claim['lease_epoch'])
        config = dict(record['context']['snapshot']['payload']['collection_config'], card_only=True, search_term_version=5)
        groups = live_groups(case.db, scope, record['suggestion_selection'], config, [1,0,0,0], False, True)
        self.assertEqual([row['reason'] for row in groups['rows'][1:]], ['early_stop']*3)

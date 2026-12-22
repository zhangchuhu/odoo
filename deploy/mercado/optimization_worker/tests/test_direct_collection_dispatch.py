import unittest
from unittest.mock import Mock, patch

from optimization_worker.interactive_dispatcher import research_prompt
from optimization_worker.research_return_bridge import build_bridge


class DirectDispatchTests(unittest.TestCase):
    def setUp(self):
        self.record = {'state': 'prepared', 'context': {'snapshot': {'payload': {
            'collection_mode': 'shein-codex-v1',
            'collection_config': {'strategy': 'shein-home-v1', 'platform': 'shein-us'}}}},
            'collector_plan': {'plan': {'strategy': 'shein-home-v1'}}}

    def test_card_search_does_not_wait_for_legacy_binding(self):
        for platform, strategy in [('shein-us', 'shein-home-v1'), ('mercado-libre-mx', 'card-home-v4')]:
            payload = {'collection_mode': 'card-only-v1',
                       'collection_config': {'platform': platform, 'strategy': strategy}}
            store = Mock()
            record = {'state': 'prepared', 'context': {'snapshot': {'payload': payload}}}
            store.inspect.return_value = record
            with patch('optimization_worker.tab_receipt_store.TabReceiptStore') as ledger:
                bridge = build_bridge('8b4f7606-7811-4070-925d-d21cc78f13f0',
                                      Mock(research_ledger_enabled=False), store, 'journal')
                state = bridge.handlers['binding_status']({}, {})
                self.assertFalse(state['anchor_required'])
                self.assertNotIn('window_selection', state)
                self.assertEqual(state['next_operation'], 'prepare_suggestions')
                record['suggestion_bootstrap'] = {'anchor': 'dress'}
                self.assertEqual(bridge.handlers['binding_status']({}, {})['next_operation'], 'record_suggestions')
                record['suggestion_unavailable'] = {'reason': 'suggestions_unavailable'}
                self.assertEqual(bridge.handlers['binding_status']({}, {})['next_operation'], 'seal_suggestions')
                record['suggestion_selection'] = {'queries': []}
                self.assertEqual(bridge.handlers['binding_status']({}, {})['next_operation'], 'plan')
                record['collector_plan'] = {'plan': {'strategy': strategy}}
                self.assertEqual(bridge.handlers['binding_status']({}, {})['next_operation'], 'search_next')
                ledger.assert_not_called()
                bridge.close()

    def test_saved_read_only_advances_its_own_lease(self):
        import sqlite3
        import tempfile
        from contextlib import closing
        from pathlib import Path
        from optimization_worker.home_suggestion_checkpoint import initialize, save_read

        request = '8b4f7606-7811-4070-925d-d21cc78f13f0'
        store = Mock()
        self.record['context']['snapshot']['payload']['collection_mode'] = 'card-only-v1'
        del self.record['collector_plan']
        self.record['suggestion_bootstrap'] = {'digest': 'draft'}
        store.inspect.return_value = self.record
        with tempfile.TemporaryDirectory() as folder:
            ledger = Path(folder) / 'test.sqlite'
            with closing(sqlite3.connect(ledger)) as db, db:
                initialize(db)
                save_read(db, (request, 'draft', 3), {
                    'prefix': 'dress', 'state': 'observed', 'evidence_sha256': 'a' * 64,
                    'observed_at': '2026-12-18T05:01:00Z',
                }, fence=lambda: True, verify_evidence=lambda sha: True)
            bridge = build_bridge(request, Mock(research_ledger_enabled=False), store,
                                  'journal', ledger_path_override=ledger)
            try:
                status = bridge.handlers['binding_status']
                self.assertEqual(status({'lease_epoch': 3}, {})['next_operation'], 'seal_suggestions')
                self.assertEqual(status({'lease_epoch': 4}, {})['next_operation'], 'record_suggestions')
            finally:
                bridge.close()

    def test_card_prompt_separates_screenshot_fallback_from_browser_failure(self):
        payload = self.record['context']['snapshot']['payload']
        payload['collection_mode'] = 'card-only-v1'
        del self.record['collector_plan']
        prompt = research_prompt(self.record)
        self.assertIn('suggestions_unavailable', prompt)
        self.assertIn('seal_suggestions', prompt)
        self.assertIn('data.profile', prompt)
        self.assertIn('selection.queries[].text', prompt)
        self.assertIn('"code":"browser_unavailable"', prompt)
        self.assertIn('无需绑定', prompt)
        restored = research_prompt(dict(self.record, collector_plan={'strategy': 'shein-home-v1'}))
        self.assertNotIn('prepare_suggestions', restored)
        self.assertIn('search_next', restored)

    def test_direct_gallery_continues_from_verified_detail_url_without_new_search(self):
        self.record['context']['snapshot']['payload']['collection_mode'] = 'card-only-v1'
        prompt = research_prompt(dict(self.record, action='collect_candidate_images'))
        self.assertIn('binding.gallery_step', prompt)
        self.assertIn('detail_url', prompt)
        self.assertIn('direct_gallery_manifest', prompt)
        self.assertIn('新标签', prompt)
        self.assertNotIn('prepare_suggestions', prompt)
        self.assertNotIn('search_next', prompt)

    def test_shared_chrome_entry_for_search_and_gallery(self):
        for platform, strategy in [('shein-us', 'shein-home-v1'), ('mercado-libre-mx', 'card-home-v4')]:
            for rounds in (False, True):
                payload = {'collection_mode': 'card-only-v1', 'collection_config': {
                    'platform': platform, 'strategy': strategy, 'homepage_rounds': rounds}}
                if rounds:
                    payload['search_group_schema'] = 5
                for operation in ('browse_research', 'collect_candidate_images'):
                    with self.subTest(platform=platform, rounds=rounds, operation=operation):
                        action = {'action': operation, 'context': {'snapshot': {'payload': payload}}}
                        instructions = research_prompt(action).split('任务数据：', 1)[0]
                        self.assertEqual(instructions.count('cua.getApp("Google Chrome")'), 1)
                        self.assertEqual(instructions.count('timeout_ms=90000'), 1)
                        for text in ('getBrowser', 'createBrowserTab', '不能据此上报浏览器失联',
                                     'gallery_url', '未决操作', 'reconcile_image',
                                     'failure.decision=retry', 'failure.decision=skipped'):
                            self.assertIn(text, instructions)
                        if platform == 'shein-us':
                            self.assertIn('导出单件失败回执',instructions)
                            self.assertIn('gallery_retry',instructions)
                            self.assertIn('--gallery-unavailable',instructions)
                            self.assertIn('没有错误码',instructions)
                        self.assertEqual('旧版面板显示长 JSON' in instructions, platform == 'shein-us')
                        self.assertEqual('Mercado 直接使用本步' in instructions, platform == 'mercado-libre-mx')
                        if operation == 'collect_candidate_images':
                            self.assertIn('binding.gallery_step', instructions)
                            self.assertNotIn('search_next', instructions)
                            self.assertNotIn('prepare_suggestions', instructions)
                        else:
                            self.assertIn('search_next', instructions)
                            if rounds and platform == 'shein-us':
                                self.assertIn('用站内搜索框真实搜索', instructions)

    def test_browser_pause_is_bound_to_frozen_gallery_step(self):
        from optimization_worker.research_return_bridge import gallery_wait_reason, next_gallery_step
        code = 'browser_unavailable'
        for platform, strategy, prefix, url in (
                ('shein-us', 'shein-home-v1', '', 'https://us.shein.com/Dress-p-{}.html'),
                ('mercado-libre-mx', 'card-home-v4', 'MLM', 'https://articulo.mercadolibre.com.mx/MLM-{}-dress-_JM')):
            with self.subTest(platform=platform):
                candidates = [dict(platform=platform, item_id=prefix+i, url=url.format(i)) for i in ('123', '456')]
                first, second = [platform + ':' + c['item_id'] for c in candidates]
                pending = {'ledger_v1': True, 'result': {'candidates': candidates, 'ranking_manifest': {'k': 2}}}
                payload = {'collection_mode': 'card-only-v1', 'collection_config': {
                    'platform': platform, 'strategy': strategy}}
                record = dict(state='candidate_images_pending', collector_pending=pending,
                              context={'snapshot': {'payload': payload}})
                self.assertEqual(gallery_wait_reason(record, code), code)
                record['collector_plan'] = {'ranked_policy': {'platform': platform}}
                self.assertEqual(gallery_wait_reason(dict(record, state='prepared'), code), code)
                self.assertEqual(gallery_wait_reason(dict(record, collector_pending=dict(pending, ledger_v1=False)), code), code)

                def check_pause(identity, stage, order=None):
                    step = next_gallery_step(record)
                    self.assertEqual((step['identity'], step['stage'], step.get('order')), (identity, stage, order))
                    self.assertEqual(gallery_wait_reason(record, code), 'ranked_browser_retry')
                    for barrier in ('captcha_required', 'login_required'):
                        self.assertEqual(gallery_wait_reason(record, barrier), barrier)
                    self.assertEqual(gallery_wait_reason(record, code), 'ranked_browser_wait')

                check_pause(first, 'manifest')
                # A skipped item can be replaced without a stage or order change.
                replacement = dict(record, collector_pending=dict(
                    pending, gallery_skips=[{'identity': first, 'reason': 'retry_exhausted'}]))
                self.assertEqual(next_gallery_step(replacement)['identity'], second)
                self.assertEqual(gallery_wait_reason(replacement, code), 'ranked_browser_retry')
                self.assertEqual(gallery_wait_reason(replacement, code), 'ranked_browser_wait')
                pending['gallery_manifests'] = {first: {'images': ['a', 'b']}}
                check_pause(first, 'image', 0)
                pending['candidate_uploads'] = {first + ':0': {'state': 'confirmed'}}
                check_pause(first, 'image', 1)
                pending['candidate_uploads'][first + ':1'] = {'state': 'confirmed'}
                check_pause(second, 'manifest')

    def test_shein_manifest_preserves_variant_and_supports_legacy_panel(self):
        from optimization_worker.research_return_bridge import next_gallery_step
        self.record['context']['snapshot']['payload']['collection_mode'] = 'card-only-v1'
        url = 'https://us.shein.com/Dress-p-123.html'
        candidate = dict(platform='shein-us', item_id='123', url=url, raw_url=url+'?sku=black#search')
        action = dict(self.record, action='collect_candidate_images',state='candidate_images_pending',
                      collector_pending={'result': {'candidates': [candidate]}})
        step = next_gallery_step(action)
        self.assertEqual(step['gallery_url'],url+'?sku=black#codex-gallery=123')
        self.assertEqual(step['export_prefix'],'shein-gallery-123-')
        for term in ('导出图库清单','旧版','90000','export_prefix','cua.getApp("Google Chrome")',
                     'getBrowser','createBrowserTab','原生窗口','权限限制'):
            self.assertIn(term, research_prompt(action))
        self.assertNotIn('用站内搜索框真实搜索',research_prompt(action))

    def test_mercado_gallery_packet_is_scoped_to_current_candidate(self):
        from optimization_worker.research_return_bridge import next_gallery_step
        payload = self.record['context']['snapshot']['payload']
        payload.update(collection_mode='card-only-v1',collection_config={
            'platform':'mercado-libre-mx','strategy':'card-home-v4'})
        action = dict(self.record, action='collect_candidate_images',state='candidate_images_pending',
                      collector_pending={'result': {'candidates': [
                          dict(platform='mercado-libre-mx',item_id='MLM42',
                               url='https://articulo.mercadolibre.com.mx/MLM-42-test-_JM',
                               raw_url='https://articulo.mercadolibre.com.mx/MLM-42-test-_JM?searchVariation=123#position=7')]}})
        step = next_gallery_step(action)
        self.assertEqual(step['export_prefix'],'mercado-gallery-MLM42-')
        self.assertEqual(step['gallery_url'],
                         'https://articulo.mercadolibre.com.mx/MLM-42-test-_JM?searchVariation=123#codex-gallery=MLM42')
        self.assertIn('gallery_url', research_prompt(action))
        self.assertIn('gallery_thumbnail_only', research_prompt(action))
        self.assertIn('cua.getApp("Google Chrome")', research_prompt(action))
        self.assertIn('链接首行', research_prompt(action))
        self.assertIn('导出图库清单', research_prompt(action))
        self.assertIn('$HOME/Downloads/',research_prompt(action))

    def test_search_and_gallery_prompts_drive_direct_reads(self):
        self.assertIn('search_next', research_prompt(self.record))
        gallery = research_prompt(dict(self.record, action='collect_candidate_images'))
        self.assertIn('direct_gallery_manifest', gallery)
        self.assertNotIn('连接当前任务', gallery)

    def test_continuous_snapshot_uses_term_handoff_only(self):
        self.record['context']['snapshot']['payload']['search_mode'] = 'continuous-v1'
        prompt = research_prompt(self.record)
        self.assertIn('search_term_save', prompt)
        self.assertNotIn('shein-search-<operation_id>.json', prompt)

    def test_restored_plan_never_starts_native_supervisor(self):
        store = Mock()
        store.inspect.return_value = self.record
        client = Mock(research_ledger_enabled=False)
        with patch('optimization_worker.host_session.fence'), patch(
                'optimization_worker.tab_receipt_factory.build_native_broker') as native:
            bridge = build_bridge('8b4f7606-7811-4070-925d-d21cc78f13f0', client, store, 'journal')
            bridge.close()
            native.assert_not_called()

    def test_direct_write_is_fenced_to_signed_current_scope(self):
        from optimization_worker.domain import canonical_hash
        request = '8b4f7606-7811-4070-925d-d21cc78f13f0'
        claim = dict(company_id=2, snapshot_id=3, input_hash='input', lease_epoch=2)
        binding = dict(company_id=2, snapshot_id=3, input_hash='input', request_id=request)
        binding['digest'] = canonical_hash(binding)
        self.record['collector_plan'] = binding
        store = Mock()
        store.inspect.return_value = self.record
        with patch('optimization_worker.host_session.fence') as fence, patch(
                'optimization_worker.host_session.worker_records',
                return_value=[{'request_id': request, 'claim': claim}]):
            bridge = build_bridge(request, Mock(research_ledger_enabled=False), store, 'journal')
            bridge.write_guard()
            fence.assert_called_with(unittest.mock.ANY, 'journal', request, expected_claim=claim)
            binding['snapshot_id'] += 1
            with self.assertRaisesRegex(ValueError, 'scope'):
                bridge.write_guard()

    def test_gallery_status_uses_committed_receipts_only(self):
        record = dict(self.record, state='candidate_images_pending', collector_pending={
            'result': {'candidates': [dict(platform='shein-us', item_id='123', url='page')]}})
        store = Mock()
        store.inspect.return_value = record
        with patch('optimization_worker.tab_receipt_store.TabReceiptStore') as ledger:
            bridge = build_bridge('8b4f7606-7811-4070-925d-d21cc78f13f0',
                                  Mock(research_ledger_enabled=False), store, 'journal')
            state = bridge.handlers['binding_status']({}, {})
            self.assertEqual(state['gallery_step']['stage'], 'manifest')
            self.assertFalse(state['anchor_required'])
            ledger.assert_not_called()


class PilotDispatchTests(unittest.TestCase):
    def test_gate_scoped_to_direct_shein_dress(self):
        from optimization_worker.home_suggestion_bootstrap import pilot_enabled
        from optimization_worker.tests.test_shein_research_terms import fixture
        record, claim, profile = fixture()
        for setting in ('off', '', '15', '0,5', '5,', ' 5', '5,invalid'):
            with patch.dict('os.environ', SHEIN_DRESS_V4_SNAPSHOTS=setting):
                self.assertFalse(pilot_enabled(record, claim, profile))
        with patch.dict('os.environ', SHEIN_DRESS_V4_SNAPSHOTS='5'):
            self.assertTrue(pilot_enabled(record, claim, profile))
        with patch.dict('os.environ', SHEIN_DRESS_V4_SNAPSHOTS='all'):
            self.assertTrue(pilot_enabled(record, claim, profile))
            self.assertFalse(pilot_enabled(record, claim, dict(profile, category_code='skirt')))
            cfg = record['context']['snapshot']['payload']['collection_config']
            for change in [dict(full_homepage=False), dict(homepage_rounds=False),
                           dict(platform='mercado-libre-mx', strategy='card-home-v4')]:
                with patch.dict(cfg, change):
                    self.assertFalse(pilot_enabled(record, claim, profile))

class FixedCommandTests(unittest.TestCase):
    def test_no_tempfile_in_card_search(self):
        payload = dict(collection_mode='card-only-v1',collection_config=dict(platform='shein-us',strategy='shein-home-v1'))
        prompt = research_prompt(dict(context=dict(snapshot=dict(payload=payload))))
        for part in ('--operation binding_status', '--operation search_next', "printf '%s'", '禁止 heredoc'):
            self.assertIn(part,prompt)

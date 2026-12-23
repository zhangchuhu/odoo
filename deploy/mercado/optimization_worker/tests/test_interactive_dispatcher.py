import subprocess
from contextlib import closing
import tempfile
from pathlib import Path
import unittest

from optimization_worker.interactive_dispatcher import Dispatcher


class Store:
    def __init__(self):
        self.action = {'request_id': 'r1', 'task_type': 'research.bestseller', 'state': 'prepared', 'action': 'browse_research'}
    def next(self, **kw):
        return dict(self.action)
    def inspect(self, request):
        return dict(self.action)

class StopDiagnosticTests(unittest.TestCase):
    def test_preparation_checkpoint_advances_only_once(self):
        store = Store()
        fields = {}
        store.inspect = lambda _: dict(store.action, **fields)
        def runner(*args, **kwargs):
            fields['suggestion_bootstrap'] = {'digest': 'a'*64}
            return subprocess.CompletedProcess(args[0], 0)
        with tempfile.TemporaryDirectory() as tmp:
            dispatcher = Dispatcher(Path(tmp)/'journal', store, runner=runner, host_probe=lambda:True)
            self.assertEqual(dispatcher.tick(), 'progress')
            self.assertEqual(dispatcher.tick(), 'unknown')
            self.assertEqual(dispatcher.failure_diagnostic('r1')['code'], 'no_persisted_progress')


    def test_verification_tool_telemetry_never_records_raw_input_or_output(self):
        from optimization_worker.interactive_dispatcher import _captcha_tool_signal
        item={'type':'mcp_tool_call','server':'computer-use','tool':'click','status':'completed','arguments':{'secret':'PRIVATE'},'result':{'content':[{'text':'CAPTCHA'}]}}
        self.assertEqual(_captcha_tool_signal('item.started',item),'click_started')
        self.assertEqual(_captcha_tool_signal('item.completed',item),'click_returned')
        self.assertEqual(_captcha_tool_signal('item.completed',dict(item,status='failed')),'click_failed')
        self.assertEqual(_captcha_tool_signal('item.completed',dict(item,tool='js')),'script_returned')
        self.assertEqual(_captcha_tool_signal('item.completed',dict(item,server='node_repl',tool='js')),'script_returned')
        self.assertIsNone(_captcha_tool_signal('item.completed',dict(item,server='private')))
        self.assertIsNone(_captcha_tool_signal('item.completed',dict(item,tool='SECRET')))
    def test_gallery_stop_diagnostics_distinguish_count_navigation_and_source(self):
        from optimization_worker.interactive_dispatcher import _agent_stop_signals
        self.assertIn('gallery_count_unverified',_agent_stop_signals('无法确认图库照片总数'))
        self.assertIn('gallery_navigation_blocked',_agent_stop_signals('无法切换到下一张图片'))
        self.assertIn('gallery_source_mismatch',_agent_stop_signals('所选地址未匹配当前可见原图'))
        self.assertIn('gallery_order_unverified',_agent_stop_signals('图片顺序无法确认'))

    def test_english_stop_signals_and_topics_are_bounded(self):
        from optimization_worker.interactive_dispatcher import _agent_stop_signals, _agent_message_topics
        text="No browser window is available; please use the collector manually. SECRET_VALUE"
        self.assertIn('browser_unavailable',_agent_stop_signals(text))
        self.assertIn('browser',_agent_message_topics(text))
        self.assertIn('collector',_agent_message_topics(text))
        self.assertNotIn('SECRET_VALUE',str(_agent_stop_signals(text)+_agent_message_topics(text)))

    def test_gallery_stage_is_classified_without_candidate_information(self):
        from optimization_worker.interactive_dispatcher import _diagnostic_gallery_stage
        record={'state':'candidate_images_pending','collector_pending':{'result':{'candidates':[{'platform':'shein-us','item_id':'secret','url':'https://example.test/private'}]}}}
        self.assertEqual(_diagnostic_gallery_stage(record),'manifest')
        self.assertEqual(_diagnostic_gallery_stage({'state':'prepared'}),'not_gallery')
        self.assertEqual(_diagnostic_gallery_stage({'state':'candidate_images_pending'}),'unavailable')

    def test_diagnostics_classify_agent_stop_without_storing_private_text(self):
        import json,sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'journal'
            def runner(*args,**kwargs):
                event={'type':'item.completed','item':{'type':'agent_message','text':'无法读取截图，需用户操作。PRIVATE-SECRET'}}
                kwargs['stdout'].write((json.dumps(event)+'\n').encode())
                return subprocess.CompletedProcess(args[0],0)
            self.assertEqual(Dispatcher(path,Store(),runner=runner,host_probe=lambda:True).tick(),'unknown')
            with closing(sqlite3.connect(path)) as db:
                rows=db.execute("SELECT code FROM invocation_telemetry WHERE stage='agent_stop_signal'").fetchall()
                self.assertIn(('screenshot_unavailable',),rows)
                self.assertIn(('manual_action_reported',),rows)
                self.assertNotIn('PRIVATE-SECRET',str(db.execute('SELECT * FROM invocation_telemetry').fetchall()))

class ProcessTelemetryTest(unittest.TestCase):
    def test_records_structural_events_and_stderr_presence_only(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'journal'
            def runner(*args,**kwargs):
                kwargs['stdout'].write(b'{"type":"item.completed","item":{"type":"mcp_tool_call","secret":"private-prompt"}}\n')
                kwargs['stderr'].write(b'secret-token')
                return subprocess.CompletedProcess(args[0],1)
            self.assertEqual(Dispatcher(path,Store(),runner=runner,host_probe=lambda:True).tick(),'unknown')
            with closing(sqlite3.connect(path)) as db:
                rows=db.execute('select stage,code,elapsed_ms,stderr_present from invocation_telemetry order by id').fetchall()
            self.assertEqual(rows[0][0:2],('process','started'))
            self.assertIn(('process','nonzero'),[(r[0],r[1]) for r in rows])
            self.assertEqual(rows[-1][3],1)
            self.assertNotIn('secret-token',str(rows)); self.assertNotIn('private-prompt',str(rows))


def test_no_duplicate_after_ambiguous_timeout(tmp_path):
    store = Store()
    calls = []
    def runner(*args, **kwargs):
        calls.append(1)
        raise subprocess.TimeoutExpired(args[0], 1)
    d = Dispatcher(tmp_path / 'journal.sqlite', store, runner=runner, host_probe=lambda:True)
    assert d.tick() == 'unknown'
    assert d.tick() == 'unknown'
    assert len(calls) == 1


def test_checkpoint_change_allows_next_invocation(tmp_path):
    store = Store()
    def runner(*args, **kwargs):
        store.action['state'] = 'candidate_images_pending'
        store.action['action'] = 'collect_candidate_images'
        return subprocess.CompletedProcess(args[0], 0)
    d = Dispatcher(tmp_path / 'journal.sqlite', store, runner=runner, host_probe=lambda:True)
    assert d.tick() == 'progress'
    assert d.tick() == 'unknown'


def test_waiting_request_does_not_launch(tmp_path):
    store = Store()
    store.action['action'] = 'waiting'
    assert Dispatcher(tmp_path / 'journal.sqlite', store).tick() == 'idle'


class DispatcherTests(unittest.TestCase):
    def test_gallery_prompt_attempts_visible_verification_before_waiting(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'action':'collect_candidate_images'})
        self.assertIn('reserve_captcha_attempt',prompt)
        self.assertIn('验证码自行消失',prompt)
        self.assertIn('三次',prompt)
        self.assertIn('缩略图与放大图不一致',prompt)
        self.assertIn('gallery_not_available',prompt)

    def test_shein_home_prompt_uses_card_sales_and_required_reviews(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'action':'browse_research','context':{'snapshot':{'payload':{'collection_config':{'strategy':'shein-home-v1'}}}}})
        for text in ('SHEIN US','shein-home-v1','搜索卡片','评论数','只采集首页','最多 30'):
            self.assertIn(text,prompt)
    def test_shein_resume_uses_existing_plan(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'action':'browse_research','collector_plan':{'strategy':'shein-home-v1','queries':['skirt set']}})
        self.assertIn('不要重新调用 prepare_suggestions',prompt)
    def test_shein_prompt_attempts_visible_verification(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'action':'browse_research','collector_plan':{'strategy':'shein-home-v1'}})
        self.assertIn('reserve_captcha_attempt',prompt)
        self.assertIn('验证码自行消失',prompt)
    def test_shein_prompt_submits_before_reconciliation(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'action':'browse_research','collector_plan':{'strategy':'shein-home-v1'}})
        self.assertIn('回传当前任务证据',prompt)
        self.assertIn('submit_staged',prompt)
        self.assertIn('首次提交前不要调用 reconcile_evidence',prompt)
        self.assertIn('常规视觉预算 30 个',prompt)
        self.assertIn('只按 next_candidate 给出的下一步推进，直到返回 finish',prompt)
    def test_card_v3_progress_preserves_page_checkpoint_count(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store=Store();dispatcher=Dispatcher(Path(tmp.name)/'dispatch.sqlite',store,progress_probe=lambda _:(1,0,0,8,4))
        self.assertEqual(dispatcher._verified_progress('r'),(1,0,0,8,4))
        dispatcher.progress_probe=lambda _:(1,0,0,8,-1)
        with self.assertRaises(ValueError):dispatcher._verified_progress('r')
    def test_505_partial_search_detail_progress_reports_failed_check(self):
        from optimization_worker.interactive_dispatcher import DetailsBeforeThreeGroups
        with tempfile.TemporaryDirectory() as tmp:
            dispatcher = Dispatcher(Path(tmp)/'dispatch.sqlite', Store(), progress_probe=lambda _: (0,23,15,9,46))
            with self.assertLogs('optimization_worker.interactive_dispatcher', level='WARNING') as logs:
                with self.assertRaises(DetailsBeforeThreeGroups):
                    dispatcher._verified_progress('request-505')
            self.assertIn('reason=details_before_three_groups completed_groups=0 details=23 photos=15', logs.output[0])
            self.assertIn('durable_steps=46', logs.output[0])

    def test_505_verified_first_term_can_handoff_to_gallery(self):
        from optimization_worker.interactive_dispatcher import ContinuousSearchProgress
        store = Store()
        def child(*args, **kwargs):
            store.action.update(state='candidate_images_pending', action='collect_candidate_images')
            return subprocess.CompletedProcess([], 0)
        progress = iter([0, ContinuousSearchProgress((0,23,15,9,46))])
        with tempfile.TemporaryDirectory() as tmp:
            dispatcher = Dispatcher(Path(tmp)/'dispatch.sqlite', store, runner=child,
                                    progress_probe=lambda _: next(progress), host_probe=lambda: True)
            self.assertEqual(dispatcher.tick(), 'progress')

    def test_card_v3_prompt_preserves_page_and_visual_limits(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'action':'browse_research','collector_plan':{'strategy':'card-visual-v3'}})
        for text in ('card-visual-v3','前三页','100','30','min_sold','supplemental'):
            self.assertIn(text,prompt)
        self.assertNotIn('time_budget_exhausted',prompt)
    def test_card_timeout_needs_same_request_and_new_durable_steps(self):
        from optimization_worker.interactive_dispatcher import ContinuousSearchProgress
        from optimization_worker.domain import canonical_hash
        for new_plan, steps, expected in [(True, 7, 'progress'), (False, 8, 'progress'),
                                          (False, 7, 'unknown'), (True, 0, 'unknown')]:
            with self.subTest(new_plan=new_plan, steps=steps), tempfile.TemporaryDirectory() as tmp:
                store = Store()
                store.action['context'] = {'snapshot': {'payload': {'collection_mode': 'card-only-v1',
                    'collection_config': {'platform':'shein-us','strategy':'shein-home-v1'}}}}
                plan = {'request_id':'r1','plan':{'strategy':'shein-home-v1'}}
                plan['digest'] = canonical_hash(plan)
                if not new_plan:
                    store.action['collector_plan'] = plan
                progress = [0 if new_plan else ContinuousSearchProgress((1,2,1,8,7))]
                def runner(*args,**kwargs):
                    store.action['collector_plan'] = plan
                    progress[0] = ContinuousSearchProgress((1,2,1,8,steps))
                    raise subprocess.TimeoutExpired(args[0],1)
                dispatcher = Dispatcher(Path(tmp)/'journal',store,runner=runner,host_probe=lambda:True,
                                        progress_probe=lambda _request:progress[0])
                self.assertEqual(dispatcher.tick(),expected)

    def test_visual_v2_timeout_continues_only_after_durable_progress(self):
        store=Store();store.action['collector_plan']={'plan':{'strategy':'visual-v2'}}
        progress=[(3,0,0,8)]
        def runner(*args,**kwargs):
            progress[0]=(3,1,1,8)
            raise subprocess.TimeoutExpired(args[0],1)
        with tempfile.TemporaryDirectory() as tmp:
            dispatcher=Dispatcher(Path(tmp)/'journal',store,runner=runner,host_probe=lambda:True,
                                  progress_probe=lambda _request:progress[0])
            self.assertEqual(dispatcher.tick(),'progress')

    def test_visual_v2_progress_supports_nine_groups_and_expansion_checkpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            dispatcher=Dispatcher(Path(tmp)/'journal',Store(),host_probe=lambda:True,
                                  progress_probe=lambda _request:(9,120,2,14))
            self.assertEqual(dispatcher._verified_progress('r'),(9,120,2,14))
    def test_visual_v2_prompt_uses_task_threshold_and_no_time_budget(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'action':'browse_research','collector_plan':{'strategy':'visual-v2'}})
        self.assertIn('visual-v2',prompt)
        self.assertIn('candidate_primary',prompt)
        self.assertNotIn('time_budget_exhausted',prompt)
        self.assertNotIn('先按后台顺序核验重复候选',prompt)
        self.assertIn('至少等待 30 秒',prompt)
        self.assertIn('window_registration_failed',prompt)
        self.assertIn('不得用 page_unreadable 代替窗口绑定失败',prompt)
    def test_child_failure_resumes_only_new_confirmed_gallery_operations(self):
        from copy import deepcopy
        from optimization_worker.domain import canonical_hash

        store = Store()
        plan = {'request_id': 'r1', 'plan': {'platform': 'mercado-libre-mx'}}
        store.action['collector_plan'] = dict(plan, digest=canonical_hash(plan))
        evidence = {'cards': ['one']}
        digest = canonical_hash(evidence)
        url = 'https://www.mercadolibre.com.mx/up/MLMU100'
        source = 'https://images.mlstatic.com/one.jpg'
        identity = 'mercado-libre-mx:MLMU100'
        candidate = {'url': url, 'platform': 'mercado-libre-mx', 'item_id': 'MLMU100'}
        pending = {'artifact_id': '203', 'data': evidence, 'digest': digest, 'result': {
            'candidates': [candidate], 'evidence': [{'source': 'odoo-artifact:203:sha256:' + digest}]}}
        history = []
        def runner(*args, **kwargs):
            history.append(store.action['request_id'])
            if len(history) == 1:
                store.action.update(action='collect_candidate_images', state='candidate_images_pending',
                                    collector_artifact_id='203', collector_evidence=evidence, collector_pending=deepcopy(pending))
                raise subprocess.TimeoutExpired(args[0], 5)
            new = deepcopy(store.action['collector_pending'])
            if len(history) == 2:
                new['gallery_manifests'] = {identity: {'detail_url': url, 'images': [source],
                                                       'screenshot_path': '/private/screen', 'screenshot_sha256': 'e'*64}}
            if len(history) == 3:
                new['candidate_uploads'] = {identity+':0': {'state': 'confirmed', 'artifact_id': '204',
                                                           'digest': 'f'*64, 'order': 0, 'source': source}}
                new['result']['candidates'][0]['images'] = [{'order':0,'source':source,'artifact_id':'204','sha256':'f'*64}]
            store.action['collector_pending'] = new
            return subprocess.CompletedProcess(args[0], 1)
        with tempfile.TemporaryDirectory() as tmp:
            dispatcher = Dispatcher(Path(tmp)/'journal', store, runner=runner, host_probe=lambda:True)
            self.assertEqual([dispatcher.tick() for _ in range(5)],
                             ['progress','progress','progress','unknown','unknown'])
            self.assertEqual(history, ['r1']*4)

    def test_child_failure_keeps_uncertain_or_retired_gallery_for_reconciliation(self):
        from optimization_worker.domain import canonical_hash
        from unittest.mock import Mock
        for blocker in ('unknown_upload', 'retired', 'lost_lease', 'unverified_evidence'):
            with self.subTest(blocker=blocker), tempfile.TemporaryDirectory() as tmp:
                store = Store()
                evidence = {'cards': ['one']}
                plan = {'request_id': 'r1'}
                store.action['collector_plan'] = dict(plan, digest=canonical_hash(plan))
                def runner(*args, **kwargs):
                    digest = canonical_hash(evidence)
                    pending = {'artifact_id':'9', 'digest':digest, 'data':evidence,
                               'result':{'candidates':[], 'evidence':[{'source':'odoo-artifact:9:sha256:'+digest}]}}
                    if blocker == 'unknown_upload':
                        pending['candidate_uploads'] = {'unrelated:0': {'state':'unknown'}}
                    store.action.update(state='candidate_images_pending', collector_evidence=evidence,
                                        collector_artifact_id='8' if blocker=='unverified_evidence' else '9',
                                        collector_pending=pending, retired=blocker=='retired')
                    return subprocess.CompletedProcess(args[0], 1)
                check_lease = Mock(side_effect=[None,ValueError('lease gone')] if blocker=='lost_lease' else None)
                dispatcher = Dispatcher(Path(tmp)/'journal',store,runner=runner,before=check_lease,host_probe=lambda:True)
                self.assertEqual(dispatcher.tick(), 'unknown')

    def test_persisted_page_blocker_survives_child_failure(self):
        import sqlite3
        for reason in ('timeout', 'nonzero'):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as tmp:
                store = Store()
                def runner(*args, **kwargs):
                    store.action.update(state='waiting', reason='captcha_required', retired=True)
                    if reason == 'timeout':
                        raise subprocess.TimeoutExpired(args[0], 1)
                    return subprocess.CompletedProcess(args[0], 1)
                journal = Path(tmp) / 'journal'
                self.assertEqual(Dispatcher(journal, store, runner=runner, host_probe=lambda: True).tick(), 'progress')
                with sqlite3.connect(journal) as db:
                    self.assertEqual(db.execute('SELECT status FROM invocations').fetchone(), ('finished',))

    def test_receipt_progress_is_a_new_checkpoint(self):
        progress = [0]
        calls = []
        def runner(*args, **kwargs):
            calls.append(1)
            progress[0] += 1
            return subprocess.CompletedProcess(args[0], 0)
        with tempfile.TemporaryDirectory() as tmp:
            d = Dispatcher(Path(tmp)/'journal', Store(), runner=runner, host_probe=lambda:True,
                           progress_probe=lambda request: progress[0])
            self.assertEqual(d.tick(), 'progress')
            self.assertEqual(d.tick(), 'progress')
            self.assertEqual(len(calls), 2)

    def test_each_saved_detail_advances_the_same_three_group_checkpoint(self):
        progress = iter(((3, 0), (3, 1), (3, 1), (3, 2)))
        with tempfile.TemporaryDirectory() as tmp:
            dispatcher = Dispatcher(Path(tmp)/'journal', Store(), host_probe=lambda: True,
                                    runner=lambda *a, **k: subprocess.CompletedProcess(a[0], 0),
                                    progress_probe=lambda request: next(progress))
            self.assertEqual(dispatcher.tick(), 'progress')
            self.assertEqual(dispatcher.tick(), 'progress')

    def test_sealed_expansion_and_fourth_group_advance_verified_checkpoint(self):
        progress=iter(((3,40,0,1),(3,40,0,2),(3,40,0,2),(4,40,0,2)))
        with tempfile.TemporaryDirectory() as tmp:
            dispatcher=Dispatcher(Path(tmp)/'journal',Store(),host_probe=lambda:True,
                                  runner=lambda *a,**k:subprocess.CompletedProcess(a[0],0),
                                  progress_probe=lambda _request:next(progress))
            self.assertEqual(dispatcher.tick(),'progress')
            self.assertEqual(dispatcher.tick(),'progress')
    def test_receipts_are_not_mistaken_for_collected_cards(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        text = research_prompt({'request_id': 'r', 'action': 'browse_research'})
        self.assertIn('回执数量不代表卡片采集进度', text)
        self.assertIn('同任务同查询重新核验并采集', text)
        self.assertNotIn('按 completed 数量继续', text)

    def test_research_prompt_identifies_bound_collector(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt = research_prompt({'action':'browse_research','collector_plan':{'plan':{}}})
        self.assertIn('运营中心绑定版', prompt)
        self.assertIn('前两组 guard_active=false 是正常状态', prompt)
        self.assertIn('第三组完成后必须确认 guard_active=true', prompt)
        self.assertIn('连接当前任务后首先点击“恢复本任务采集进度”', prompt)
        self.assertIn('首次任务会按已绑定的计划初始化', prompt)
        self.assertIn('不得覆盖已有进度', prompt)
        self.assertIn('保留旧采集器弹窗及其进度', prompt)
        self.assertIn('旧标签或旧会话里遗留的错误页面不能作为新请求的页面阻塞',prompt)
        self.assertIn('先在同一标签刷新一次',prompt)
    def test_v3_recovery_opens_query_before_treating_tab_as_blocked(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'action':'browse_research','collector_plan':{'strategy':'card-visual-v3'}})
        self.assertIn('新建任务标签通常先显示平台首页',prompt)
        self.assertIn('页码为 0 时',prompt)
        self.assertIn('不得仅因尚未打开搜索页而报告 page_unreadable',prompt)
    def test_v4_suggestions_are_read_before_formal_task_tab_binding(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'action':'browse_research','context':{'snapshot':{'payload':{'collection_config':{'strategy':'card-home-v4'}}}}})
        self.assertIn('无需正式采集标签绑定',prompt)
        self.assertIn('prepare_suggestions',prompt)
        self.assertIn('record_suggestions',prompt)
        self.assertIn('seal_suggestions',prompt)
        self.assertIn('只采集首页',prompt)
        self.assertIn('cua.getApp("com.google.Chrome")',prompt)
        self.assertIn('全局枚举失败不等于页面不可读取',prompt)
    def test_both_bound_extension_titles_are_distinct_from_legacy(self):
        import json
        root = Path(__file__).resolve().parents[1]
        for folder in ('chrome_extension', 'shein_extension'):
            manifest = json.loads((root / folder / 'manifest.json').read_text())
            self.assertIn('运营中心绑定版', manifest['name'])
            self.assertIn('运营中心绑定版', manifest['action']['default_title'])
    def test_direct_task_never_infers_missing_legacy_binding_from_narration(self):
        import json
        store = Store()
        store.action['context'] = {'snapshot': {'payload': {
            'collection_mode': 'card-only-v1',
            'collection_config': {'strategy': 'shein-home-v1', 'platform': 'shein-us'}}}}
        def runner(*args, **kwargs):
            event = {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': '没有连接当前任务入口'}}
            kwargs['stdout'].write((json.dumps(event) + '\n').encode())
            return subprocess.CompletedProcess(args[0], 0)
        with tempfile.TemporaryDirectory() as tmp:
            dispatcher = Dispatcher(Path(tmp) / 'journal', store, runner=runner, host_probe=lambda: True)
            self.assertEqual(dispatcher.tick(), 'unknown')
            self.assertEqual(dispatcher.failure_diagnostic('r1')['code'], 'no_persisted_progress')

    def test_binding_failure_is_classified_without_storing_message(self):
        import json, sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'journal'
            def runner(*a, **k):
                event = {'type':'item.completed','item':{'type':'agent_message','text':'缺少连接当前任务入口 PRIVATE-SECRET'}}
                k['stdout'].write((json.dumps(event, ensure_ascii=False)+'\n').encode())
                return subprocess.CompletedProcess(a[0], 0)
            self.assertEqual(Dispatcher(path,Store(),runner=runner,host_probe=lambda:True).tick(),'unknown')
            with sqlite3.connect(path) as db:
                rows = db.execute('SELECT category FROM invocation_diagnostics').fetchall()
                self.assertEqual(rows, [('collector_binding_unavailable',)])
                self.assertNotIn('PRIVATE-SECRET', str(rows))
    def test_no_progress_records_structural_tool_failure_without_details(self):
        import json,sqlite3
        from contextlib import closing
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'journal'
            def runner(*a,**k):
                k['stdout'].write((json.dumps({'type':'item.completed','item':{'type':'mcp_tool_call','status':'failed','error':{'message':'PRIVATE-SECRET'}}})+'\n').encode())
                return subprocess.CompletedProcess(a[0],0)
            self.assertEqual(Dispatcher(path,Store(),runner=runner,host_probe=lambda:True).tick(),'unknown')
            with closing(sqlite3.connect(path)) as db:
                rows=db.execute('SELECT category FROM invocation_diagnostics').fetchall()
                self.assertEqual(rows,[('no_progress_tool_failure',)])
                self.assertNotIn('PRIVATE-SECRET',str(rows))
    def test_failed_tool_records_safe_structured_cause(self):
        import json, sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'journal'
            def runner(*a,**k):
                event={'type':'item.completed','item':{'type':'mcp_tool_call','status':'failed',
                       'server':'node_repl','tool':'js','error':{'message':'HTTP 403 forbidden token=PRIVATE-SECRET'}}}
                k['stdout'].write((json.dumps(event)+'\n').encode())
                return subprocess.CompletedProcess(a[0],0)
            self.assertEqual(Dispatcher(path,Store(),runner=runner,host_probe=lambda:True).tick(),'unknown')
            with sqlite3.connect(path) as db:
                rows=db.execute('SELECT server,tool,error_class,http_status FROM invocation_tool_failures').fetchall()
                self.assertEqual(rows,[('node_repl','js','http_forbidden',403)])
                self.assertNotIn('PRIVATE-SECRET',str(db.execute('SELECT * FROM invocation_tool_failures').fetchall()))

    def test_computer_use_native_pipe_failure_is_recorded_without_message(self):
        import json,sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'journal'
            def runner(*a,**k):
                event={'type':'item.completed','item':{'type':'mcp_tool_call','status':'failed','server':'computer-use','tool':'getApp','error':{'message':'native communication pipe closed PRIVATE-SECRET'}}}
                k['stdout'].write((json.dumps(event)+'\n').encode())
                return subprocess.CompletedProcess(a[0],0)
            self.assertEqual(Dispatcher(path,Store(),runner=runner,host_probe=lambda:True).tick(),'unknown')
            with sqlite3.connect(path) as db:
                rows=db.execute('SELECT server,tool,error_class FROM invocation_tool_failures').fetchall()
                self.assertEqual(rows,[('computer-use','getApp','native_pipe_closed')])
                self.assertNotIn('PRIVATE-SECRET',str(db.execute('SELECT * FROM invocation_tool_failures').fetchall()))

    def test_failed_tool_classifies_nested_mcp_error_without_storing_text(self):
        import json,sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'journal'
            def runner(*a,**k):
                event={'type':'item.completed','item':{'type':'mcp_tool_call','status':'failed','server':'computer-use','tool':'getApp','result':{'content':[{'type':'text','text':'native communication pipe closed SECRET_VALUE'}]}}}
                k['stdout'].write((json.dumps(event)+'\n').encode())
                return subprocess.CompletedProcess(a[0],0)
            self.assertEqual(Dispatcher(path,Store(),runner=runner,host_probe=lambda:True).tick(),'unknown')
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute('SELECT error_class FROM invocation_tool_failures').fetchall(),[('native_pipe_closed',)])
                self.assertNotIn('SECRET_VALUE',str(db.execute('SELECT * FROM invocation_tool_failures').fetchall()))

    def test_computer_use_sender_authentication_failure_is_classified(self):
        import json,sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'journal'
            def runner(*a,**k):
                event={'type':'item.completed','item':{'type':'mcp_tool_call','status':'failed','server':'computer-use','tool':'get_app_state','error':{'message':'Computer Use server error -10000: Sender process is not authenticated'}}}
                k['stdout'].write((json.dumps(event)+'\n').encode());return subprocess.CompletedProcess(a[0],0)
            self.assertEqual(Dispatcher(path,Store(),runner=runner,host_probe=lambda:True).tick(),'unknown')
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute('SELECT server,tool,error_class FROM invocation_tool_failures').fetchall(),[('computer-use','get_app_state','sender_not_authenticated')])

    def test_cua_window_loss_preserves_tool_and_error_class(self):
        import sqlite3
        import time
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'journal'
            dispatcher = Dispatcher(path, Store(), host_probe=lambda: True)
            dispatcher._tool_failure('r', 'search', {
                'server': 'cua_repl', 'tool': 'js',
                'result': {'content': [{'type': 'text', 'text': 'Computer Use server error -10005: noWindowsAvailable'}]},
            }, time.monotonic())
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute('SELECT server,tool,error_class FROM invocation_tool_failures').fetchone(),
                                 ('cua_repl', 'js', 'no_windows_available'))

    def test_failed_tool_records_only_fixed_error_signals(self):
        import json,sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'journal'
            def runner(*a,**k):
                event={'type':'item.completed','item':{'type':'mcp_tool_call','status':'failed','server':'cua','tool':'private','error':None,'result':{'content':[{'type':'text','text':'No app window visible, PRIVATE_SECRET'}]}}}
                k['stdout'].write((json.dumps(event)+'\n').encode());return subprocess.CompletedProcess(a[0],0)
            self.assertEqual(Dispatcher(path,Store(),runner=runner,host_probe=lambda:True).tick(),'unknown')
            with sqlite3.connect(path) as db:
                rows=db.execute("SELECT stage,code FROM invocation_telemetry WHERE stage IN ('tool_server_family','tool_error_signal')").fetchall()
                self.assertIn(('tool_server_family','computer_use'),rows)
                self.assertIn(('tool_error_signal','window'),rows)
                self.assertNotIn('PRIVATE_SECRET',str(db.execute('SELECT * FROM invocation_telemetry').fetchall()))

    def test_failed_tool_records_bounded_content_shape_and_server_family(self):
        import json,sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'journal'
            def runner(*a,**k):
                event={'type':'item.completed','item':{'type':'mcp_tool_call','status':'failed','server':'mcp__computer_use','tool':'private','error':None,'result':{'content':[{'type':'text','text':'SECRET_VALUE'}]}}}
                k['stdout'].write((json.dumps(event)+'\n').encode());return subprocess.CompletedProcess(a[0],0)
            self.assertEqual(Dispatcher(path,Store(),runner=runner,host_probe=lambda:True).tick(),'unknown')
            with sqlite3.connect(path) as db:
                rows=db.execute("SELECT stage,code FROM invocation_telemetry WHERE stage IN ('tool_server_family','tool_content_shape')").fetchall()
                self.assertIn(('tool_server_family','computer_use'),rows)
                self.assertIn(('tool_content_shape','list_text'),rows)
                self.assertNotIn('SECRET_VALUE',str(db.execute('SELECT * FROM invocation_telemetry').fetchall()))

    def test_failed_tool_records_bounded_error_and_result_structure(self):
        import json,sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'journal'
            def runner(*a,**k):
                event={'type':'item.completed','item':{'type':'mcp_tool_call','status':'failed','server':'secret','tool':'private','error':{'message':'SECRET_VALUE','code':-10000},'result':{'content':[],'isError':True}}}
                k['stdout'].write((json.dumps(event)+'\n').encode());return subprocess.CompletedProcess(a[0],0)
            self.assertEqual(Dispatcher(path,Store(),runner=runner,host_probe=lambda:True).tick(),'unknown')
            with sqlite3.connect(path) as db:
                rows=db.execute("SELECT stage,code FROM invocation_telemetry WHERE stage IN ('tool_error_shape','tool_result_shape')").fetchall()
                self.assertIn(('tool_error_shape','dict_code_message'),rows)
                self.assertIn(('tool_result_shape','dict_content_isError'),rows)
                self.assertNotIn('SECRET_VALUE',str(db.execute('SELECT * FROM invocation_telemetry').fetchall()))

    def test_failed_tool_records_only_allowlisted_event_shape(self):
        import json,sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'journal'
            def runner(*a,**k):
                event={'type':'item.completed','item':{'type':'mcp_tool_call','status':'failed','tool':'secret_tool','result':{'isError':True},'private_field':'SECRET_VALUE'}}
                k['stdout'].write((json.dumps(event)+'\n').encode());return subprocess.CompletedProcess(a[0],0)
            self.assertEqual(Dispatcher(path,Store(),runner=runner,host_probe=lambda:True).tick(),'unknown')
            with sqlite3.connect(path) as db:
                rows=db.execute("SELECT code FROM invocation_telemetry WHERE stage='tool_failure_shape'").fetchall()
                self.assertEqual(rows,[('tool_result_status',)])
                self.assertNotIn('SECRET_VALUE',str(db.execute('SELECT * FROM invocation_telemetry').fetchall()))
                self.assertNotIn('secret_tool',str(db.execute('SELECT * FROM invocation_telemetry').fetchall()))

    def test_failed_tool_does_not_persist_untrusted_names_or_messages(self):
        import json, sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'journal'
            def runner(*a,**k):
                event={'type':'item.completed','item':{'type':'mcp_tool_call','status':'failed',
                       'server':'secret-token','tool':'private-prompt','error':{'message':'sensitive information'}}}
                k['stdout'].write((json.dumps(event)+'\n').encode())
                return subprocess.CompletedProcess(a[0],0)
            self.assertEqual(Dispatcher(path,Store(),runner=runner,host_probe=lambda:True).tick(),'unknown')
            with sqlite3.connect(path) as db:
                rows=db.execute('SELECT server,tool,error_class FROM invocation_tool_failures').fetchall()
                self.assertEqual(rows,[('other','other','unknown')])
                self.assertNotIn('sensitive information',str(db.execute('SELECT * FROM invocation_tool_failures').fetchall()))
    def test_unknown_diagnostic_categories(self):
        import sqlite3
        from contextlib import closing
        def timed(*a, **k): raise subprocess.TimeoutExpired('private',1)
        def ioerr(*a, **k): raise OSError('secret')
        def invalid(*a, **k): raise ValueError('secret')
        for runner, expected in ((timed,'timeout'),(ioerr,'process_or_io_error'),(invalid,'preparation_or_bridge_error'),(lambda *a, **k: subprocess.CompletedProcess(a[0],0),'no_persisted_progress')):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as tmp:
                path=Path(tmp)/'journal'; d=Dispatcher(path,Store(),runner=runner,host_probe=lambda:True)
                self.assertEqual(d.tick(),'unknown')
                with closing(sqlite3.connect(path)) as db:
                    self.assertEqual(db.execute('SELECT category FROM invocation_diagnostics').fetchone()[0],expected)
    def test_no_progress_records_verified_counts_before_and_after_exit(self):
        import sqlite3
        from contextlib import closing
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'journal'
            dispatcher = Dispatcher(path, Store(), host_probe=lambda: True,
                                    progress_probe=lambda request: (1, 0, 0, 0, 4),
                                    runner=lambda *a, **k: subprocess.CompletedProcess(a[0], 0))
            self.assertEqual(dispatcher.tick(), 'unknown')
            with closing(sqlite3.connect(path)) as db:
                rows = db.execute("SELECT stage,code FROM invocation_telemetry WHERE stage LIKE 'progress_%' ORDER BY id").fetchall()
        self.assertEqual(rows, [('progress_before', '1,0,0,0,4'),
                                ('progress_after', '1,0,0,0,4')])

    def test_unknown_diagnostics_are_bounded_and_do_not_store_output(self):
        import sqlite3
        from contextlib import closing
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'journal'
            d=Dispatcher(path,Store(),runner=lambda *a,**k:subprocess.CompletedProcess(a[0],7,stdout='secret-token',stderr='private-prompt'),host_probe=lambda:True)
            self.assertEqual(d.tick(),'unknown')
            with closing(sqlite3.connect(path)) as db:
                row=db.execute('SELECT category,exit_code FROM invocation_diagnostics').fetchone()
                self.assertEqual(row,('process_nonzero',7))
                self.assertNotIn('secret-token',str(db.execute('SELECT * FROM invocation_diagnostics').fetchall()))
                self.assertNotIn('private-prompt',str(db.execute('SELECT * FROM invocation_diagnostics').fetchall()))
    def test_empty_candidate_recovery_prompts_guarded_finish(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'action':'collect_candidate_images','candidates':[]})
        self.assertIn('candidates 为空',prompt)
        self.assertIn('确认当前标签守护可用',prompt)
    def test_cases(self):
        for case in (test_no_duplicate_after_ambiguous_timeout, test_checkpoint_change_allows_next_invocation, test_waiting_request_does_not_launch, test_child_does_not_inherit_odoo_secret, test_unrelated_request_is_not_progress, test_configured_codex_home_is_forwarded_without_secrets, test_timeout_survives_dispatcher_restart):
            with self.subTest(case=case.__name__), tempfile.TemporaryDirectory() as directory:
                case(Path(directory))


def test_child_does_not_inherit_odoo_secret(tmp_path):
    import os
    from unittest.mock import patch
    store = Store()
    def runner(*args, **kwargs):
        assert 'ODOO_API_KEY' not in kwargs['env']
        return subprocess.CompletedProcess(args[0], 0)
    with patch.dict(os.environ, {'ODOO_API_KEY': 'secret'}):
        Dispatcher(tmp_path / 'j.sqlite', store, runner=runner, host_probe=lambda:True).tick()


def test_unrelated_request_is_not_progress(tmp_path):
    store = Store()
    original = dict(store.action)
    store.inspect = lambda request: original
    def runner(*args, **kwargs):
        store.action['request_id'] = 'other'
        return subprocess.CompletedProcess(args[0], 0)
    assert Dispatcher(tmp_path / 'j.sqlite', store, runner=runner, host_probe=lambda:True).tick() == 'unknown'


def test_configured_codex_home_is_forwarded_without_secrets(tmp_path):
    import os
    from unittest.mock import patch
    seen = {}
    def runner(*args, **kwargs):
        seen.update(kwargs['env'])
        return subprocess.CompletedProcess(args[0], 1)
    with patch.dict(os.environ, {'ODOO_API_KEY': 'private', 'OPTIMIZATION_INTERACTIVE_CODEX_HOME': '/tmp/codex-home'}):
        Dispatcher(tmp_path / 'j.sqlite', Store(), runner=runner, host_probe=lambda:True).tick()
    assert seen['CODEX_HOME'] == '/tmp/codex-home'
    assert 'ODOO_API_KEY' not in seen


def test_timeout_survives_dispatcher_restart(tmp_path):
    calls = []
    def runner(*args, **kwargs):
        calls.append(1)
        raise subprocess.TimeoutExpired(args[0], 1)
    path = tmp_path / 'j.sqlite'
    assert Dispatcher(path, Store(), runner=runner, host_probe=lambda:True).tick() == 'unknown'
    assert Dispatcher(path, Store(), runner=runner, host_probe=lambda:True).tick() == 'unknown'
    assert len(calls) == 1

class SocketIntegrationTests(unittest.TestCase):
    def test_subprocess_receives_request_bound_socket_and_can_return(self):
        import os
        from optimization_worker.research_bridge_socket import send
        store=Store()
        class Bridge:
            request_id='r1'
            def call(self, request, operation, data):
                self_request=request
                assert self_request == 'r1'
                store.action['state']='candidate_images_pending'
                store.action['action']='collect_candidate_images'
                return {'accepted':True}
        def runner(*args, **kwargs):
            assert 'ODOO_API_KEY' not in kwargs['env']
            result=send(kwargs['env']['OPTIMIZATION_RETURN_SOCKET'],{'operation':'finish','data':{}})
            assert result == {'accepted':True}
            return subprocess.CompletedProcess(args[0],0)
        with tempfile.TemporaryDirectory() as tmp:
            config={'home':tmp,'cwd':tmp,'computer_use_cwd':tmp}
            dispatcher=Dispatcher(Path(tmp)/'j.sqlite', store, runner=runner, host_probe=lambda:True, bridge_factory=lambda request: Bridge(),config=config)
            self.assertEqual(dispatcher.tick(),'progress')

class InvocationConfigTests(unittest.TestCase):
    def test_configuration_requires_real_absolute_paths_and_loopback_proxy(self):
        from optimization_worker.interactive_dispatcher import codex_settings
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            config={'home':str(root),'cwd':str(root),'computer_use_cwd':str(root),'proxy':'http://127.0.0.1:7897'}
            result=codex_settings(config)
            self.assertEqual(result['cwd'],str(root))
            self.assertEqual(result['env']['CODEX_HOME'],str(root))
            self.assertEqual(result['env']['HTTPS_PROXY'],'http://127.0.0.1:7897')
            for bad in ('http://example.com:7897','http://user:pass@127.0.0.1:7897','http://127.0.0.1:7897/path'):
                with self.assertRaises(ValueError): codex_settings({**config,'proxy':bad})
            with self.assertRaises(ValueError): codex_settings({**config,'cwd':'relative'})

    def test_prompt_contains_socket_protocol_and_no_base_write(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'request_id':'r','action':'browse_research'})
        for term in ('OPTIMIZATION_RETURN_SOCKET','observed_at','base64','collector_cli','飞书','验证码','实际观察时刻','完整的商品详情图库','严禁冒充成功'):
            self.assertIn(term,prompt)

    def test_runner_uses_configured_directory_proxy_and_no_business_secret(self):
        from unittest.mock import patch
        store=Store()
        with tempfile.TemporaryDirectory() as tmp:
            config={'home':tmp,'cwd':tmp,'computer_use_cwd':tmp,'proxy':'http://127.0.0.1:7897'}
            def runner(*args,**kwargs):
                self.assertEqual(kwargs['cwd'],tmp)
                self.assertIn('mcp_servers.computer-use.cwd='+__import__('json').dumps(tmp),args[0])
                self.assertEqual(kwargs['env']['CODEX_HOME'],tmp)
                self.assertEqual(kwargs['env']['HTTPS_PROXY'],config['proxy'])
                self.assertNotIn('ODOO_API_KEY',kwargs['env'])
                return subprocess.CompletedProcess(args[0],0)
            with patch.dict('os.environ',{'ODOO_API_KEY':'secret'}):
                dispatcher=Dispatcher(Path(tmp)/'j.sqlite',store,runner=runner, host_probe=lambda:True,config=config)
                self.assertEqual(dispatcher.tick(),'unknown')

class SafetyDefaultsTests(unittest.TestCase):
    def test_collection_model_is_explicit_on_every_attempt(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp:
            runner = Mock(return_value=subprocess.CompletedProcess([], 1))
            config = dict(home=tmp, cwd=tmp, computer_use_cwd=tmp)
            dispatcher = Dispatcher(Path(tmp)/'journal', Store(), runner=runner,
                                    host_probe=lambda: True, config=config)
            dispatcher.tick()
            dispatcher.acknowledge_reconciliation('r1')
            dispatcher.tick()
            self.assertEqual(runner.call_count, 2)
            for call in runner.call_args_list:
                argv = call.args[0]
                self.assertEqual(argv[argv.index('-m') + 1], 'gpt-6.1-terra')
                self.assertIn('model_reasoning_effort="medium"', argv)

    def test_missing_or_failed_probe_prevents_launch(self):
        calls=[]
        with tempfile.TemporaryDirectory() as tmp:
            runner=lambda *a,**k: calls.append(1)
            self.assertEqual(Dispatcher(Path(tmp)/'one',Store(),runner=runner).tick(),'waiting_for_host')
            self.assertEqual(Dispatcher(Path(tmp)/'two',Store(),runner=runner,host_probe=lambda:False).tick(),'waiting_for_host')
            self.assertEqual(calls,[])

    def test_mcp_cwd_is_separate_and_safely_quoted(self):
        from optimization_worker.interactive_dispatcher import codex_settings
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'computer "use"';p.mkdir()
            settings=codex_settings({'home':tmp,'cwd':tmp,'computer_use_cwd':str(p)})
            self.assertEqual(settings['mcp_override'],'mcp_servers.computer-use.cwd='+__import__('json').dumps(str(p)))

class DurableCheckpointTests(unittest.TestCase):
    def test_authorized_retry_consumes_reconciled_same_checkpoint_only_once(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp:
            runner=Mock(return_value=subprocess.CompletedProcess([],1))
            dispatcher=Dispatcher(Path(tmp)/'journal',Store(),runner=runner,host_probe=lambda:True)
            self.assertEqual(dispatcher.tick(),'unknown')
            dispatcher.acknowledge_reconciliation('r1')
            self.assertEqual(dispatcher.tick(),'unknown')
            self.assertEqual(dispatcher.tick(),'unknown')
            self.assertEqual(runner.call_count,2)

    def test_plan_change_with_unchanged_action_can_continue(self):
        store=Store()
        store.record={'state':'prepared'}
        store.inspect=lambda request: dict(store.record)
        calls=[]
        def runner(*args, **kwargs):
            calls.append(1)
            if len(calls)==1: store.record['collector_plan']={'digest':'verified-plan'}
            return subprocess.CompletedProcess(args[0],0)
        with tempfile.TemporaryDirectory() as tmp:
            dispatcher=Dispatcher(Path(tmp)/'j.sqlite',store,runner=runner,host_probe=lambda:True)
            self.assertEqual(dispatcher.tick(),'progress')
            self.assertEqual(dispatcher.tick(),'unknown')
            self.assertEqual(len(calls),2)

class ResearchResumePromptTests(unittest.TestCase):
    def test_search_requires_platform_field_and_post_action_verification(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'request_id':'r','action':'browse_research'})
        for phrase in ('不能将搜索词追加到地址栏已有网址','搜索框获得焦点','搜索结果页面和查询词','不要额外按 Return','打开任务专属标签'):
            self.assertIn(phrase,prompt)
    def test_stale_collector_does_not_confuse_request_and_collector_ids(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'request_id':'r','action':'browse_research'})
        for phrase in ('旧任务已非活动','无需确认旧采集进度','保留扩展 storage','不得把 request_id 输入采集记录 ID'):
            self.assertIn(phrase,prompt)
    def test_prompt_explicitly_reuses_binding_and_does_not_repeat_unknown_upload(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'request_id':'r','action':'collect_candidate_images','collector_plan':{'queries':['a','b','c']},'gallery_manifests':{},'candidate_uploads':{}})
        for phrase in ('collector_plan','gallery_step','gallery_manifests','unknown','不得重复上传','每次切换图片后重新点击“查看当前原图”','不得复用上一张图片的网址'):
            self.assertIn(phrase,prompt)

class SandboxProfileTests(unittest.TestCase):
    def test_profile_allowlists_only_request_socket_and_denies_known_secrets(self):
        from optimization_worker.interactive_dispatcher import socket_sandbox_overrides
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);work=root/'work';work.mkdir();home=root/'home';home.mkdir();ipc=root/'ipc';ipc.mkdir()
            values=socket_sandbox_overrides(ipc/'socket',work,home)
            joined=' '.join(values)
            self.assertIn('default_permissions="research-',joined)
            self.assertIn('extends=":read-only"',joined)
            self.assertIn(str(ipc/'socket'),joined)
            self.assertIn(str(work/'.local'),joined)
            self.assertIn(str(home/'.codex'/'auth.json'),joined)
            self.assertNotIn('danger-full-access',joined)

    def test_permission_profile_is_unique_per_invocation(self):
        from optimization_worker.interactive_dispatcher import socket_sandbox_overrides
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);work=root/'work';work.mkdir();home=root/'home';home.mkdir();ipc=root/'ipc';ipc.mkdir()
            first=socket_sandbox_overrides(ipc/'socket',work,home)
            second=socket_sandbox_overrides(ipc/'socket',work,home)
            names=lambda flags: [s for s in flags if s.startswith('default_permissions=')]
            self.assertNotEqual(names(first),names(second))

class BridgeShutdownTests(unittest.TestCase):
    def test_dispatcher_waits_for_inflight_callback_before_return(self):
        import threading
        from optimization_worker.research_bridge_socket import send
        store=Store();entered=threading.Event();release=threading.Event();finished=threading.Event()
        class Bridge:
            request_id='r1'
            def call(self, request, operation, data):
                entered.set();release.wait(20);store.action['state']='candidate_images_pending';store.action['action']='collect_candidate_images';return {'accepted':True}
        senders=[]
        def runner(*args,**kwargs):
            t=threading.Thread(target=lambda:send(kwargs['env']['OPTIMIZATION_RETURN_SOCKET'],{'operation':'finish','data':{}}));t.start();senders.append(t)
            assert entered.wait(1)
            return subprocess.CompletedProcess(args[0],0)
        with tempfile.TemporaryDirectory() as tmp:
            config={'home':tmp,'cwd':tmp,'computer_use_cwd':tmp}
            dispatcher=Dispatcher(Path(tmp)/'j.sqlite',store,runner=runner,host_probe=lambda:True,bridge_factory=lambda request:Bridge(),config=config)
            worker=threading.Thread(target=lambda:(dispatcher.tick(),finished.set()));worker.start()
            self.assertTrue(entered.wait(1));self.assertFalse(finished.wait(12.5))
            release.set();worker.join(3);senders[0].join(3);self.assertTrue(finished.is_set())

class UnknownIsolationProviderTests(unittest.TestCase):
    def test_original_unknown_request_never_returns_a_result(self):
        from optimization_worker.host_session import SessionProvider, SessionUnknown
        class Store:
            def enqueue(self,*args): pass
            def inspect(self,request): return {'state':'unknown','reason':'unknown'}
            def result(self,request): raise AssertionError('unknown request cannot be treated as result')
        with self.assertRaises(SessionUnknown):
            SessionProvider(Store()).run('research.bestseller',{}, {}, 'original')

class PrivateImageStagingTests(unittest.TestCase):
    def test_verified_image_is_staged_without_private_path(self):
        import hashlib
        from optimization_worker.interactive_dispatcher import stage_research_action
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); source=root/'original.webp';source.write_bytes(b'image fixture'); out=root/'ipc';out.mkdir();digest=hashlib.sha256(source.read_bytes()).hexdigest()
            action={'request_id':'r','image_paths':{'1':str(source)},'input_digests':{str(source):digest},'context':{'artifacts':{'1':{'digest':digest,'mime_type':'image/webp'}}}}
            result=stage_research_action(action,out)
            staged=Path(result['image_paths']['1']);self.assertEqual(staged.read_bytes(),b'image fixture');self.assertEqual(result['input_digests'][str(staged)],digest);self.assertNotIn(str(source),str(result))
    def test_changed_digest_and_symlink_are_rejected(self):
        import hashlib
        from optimization_worker.interactive_dispatcher import stage_research_action
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); source=root/'original.webp';source.write_bytes(b'image'); link=root/'link.webp';link.symlink_to(source);out=root/'ipc';out.mkdir();digest=hashlib.sha256(b'image').hexdigest()
            for path, observed, artifact in ((source,'0'*64,digest),(source,digest,'0'*64),(link,digest,digest)):
                action={'image_paths':{'1':str(path)},'input_digests':{str(path):observed},'context':{'artifacts':{'1':{'digest':artifact,'mime_type':'image/webp'}}}}
                with self.assertRaises((ValueError,OSError)):stage_research_action(action,out)

class PrivateImageInvocationTests(unittest.TestCase):
    def test_runner_reads_staged_image_and_original_path_is_absent(self):
        import hashlib,json
        class StagedStore(Store):
            def __init__(self, source):
                super().__init__();digest=hashlib.sha256(source.read_bytes()).hexdigest()
                self.action.update(image_paths={'1':str(source)},input_digests={str(source):digest},context={'artifacts':{'1':{'digest':digest,'mime_type':'image/webp'}}})
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source=root/'secret.webp';source.write_bytes(b'source image');store=StagedStore(source);seen=[]
            class Bridge: request_id='r1'
            def runner(*args,**kwargs):
                prompt=kwargs['input'];self.assertNotIn(str(source),prompt)
                action=json.loads(prompt.split('任务数据：\n',1)[1]);staged=Path(action['image_paths']['1'])
                self.assertEqual(staged.read_bytes(),b'source image');seen.append(staged)
                store.action['state']='candidate_images_pending'
                return subprocess.CompletedProcess(args[0],0)
            config={'home':tmp,'cwd':tmp,'computer_use_cwd':tmp}
            d=Dispatcher(root/'journal',store,runner=runner,host_probe=lambda:True,bridge_factory=lambda request:Bridge(),config=config)
            self.assertEqual(d.tick(),'progress');self.assertFalse(seen[0].exists())

class ReturnInterpreterTests(unittest.TestCase):
    def test_bridge_prompt_uses_current_python_executable(self):
        import sys
        from optimization_worker.interactive_dispatcher import research_prompt
        self.assertIn(sys.executable+' -m optimization_worker.research_bridge_socket',research_prompt({'request_id':'r'}))

class StagedImageTypeTests(unittest.TestCase):
    def test_staged_suffix_follows_verified_artifact_mime(self):
        import hashlib
        from optimization_worker.interactive_dispatcher import stage_research_action
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);s=root/'original';s.write_bytes(b'abc');o=root/'out';o.mkdir();d=hashlib.sha256(b'abc').hexdigest()
            a={'image_paths':{'1':str(s)},'input_digests':{str(s):d},'context':{'artifacts':{'1':{'digest':d,'mime_type':'image/webp'}}}}
            self.assertEqual(Path(stage_research_action(a,o)['image_paths']['1']).suffix,'.webp')

class SourceImageAttachmentTests(unittest.TestCase):
    def test_staged_first_source_image_is_attached_to_codex(self):
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source=root/'a.jpg';source.write_bytes(b'img');digest=hashlib.sha256(b'img').hexdigest();store=Store()
            store.action.update(image_paths={'1':str(source)},input_digests={str(source):digest},context={'artifacts':{'1':{'digest':digest,'mime_type':'image/jpeg'}},'snapshot':{'payload':{'source_image_artifact_ids':[1]}}})
            class Bridge:request_id='r1'
            def runner(*args,**kwargs):
                cmd=args[0];self.assertIn('--image',cmd);p=Path(cmd[cmd.index('--image')+1]);self.assertEqual(p.read_bytes(),b'img');self.assertNotEqual(p,source)
                store.action['state']='candidate_images_pending';return subprocess.CompletedProcess(cmd,0)
            config={'home':tmp,'cwd':tmp,'computer_use_cwd':tmp}
            self.assertEqual(Dispatcher(root/'journal',store,runner=runner,host_probe=lambda:True,bridge_factory=lambda _:Bridge(),config=config).tick(),'progress')

class PlanPromptContractTests(unittest.TestCase):
    def test_prompt_explains_plan_contract(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        text=research_prompt({'request_id':'r'})
        for term in ('category_code','womens_pants_set','query_seeds','source_artifact_id','viewed_source_sha256','颜色','尺码','具体子类'):
            self.assertIn(term,text)

class ResearchSearchSessionPromptTests(unittest.TestCase):
    def test_home_resume_distinguishes_saved_sales_from_pending_visual(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'request_id':'r','collector_plan':{'strategy':'card-home-v4'}})
        self.assertIn('visual_candidate_status',prompt)
        self.assertIn('已有视觉待办时不要再次核验销量',prompt)

    def test_home_page_failure_requires_observed_diagnostic(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'request_id':'r','collector_plan':{'strategy':'card-home-v4'}})
        for phrase in ('stage、symptom、page_type、tab_match','extension_error','视觉候选接口没有待办不代表页面不可读'):
            self.assertIn(phrase,prompt)

    def test_home_disconnected_checkpoint_recovers_connection(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'request_id':'r','collector_plan':{'strategy':'card-home-v4'}})
        self.assertIn('checkpoint_disconnected 不是页面不可读',prompt)
        self.assertIn('连接当前任务',prompt)

    def test_gallery_page_failure_requires_observed_diagnostic(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'request_id':'r','action':'collect_candidate_images','collector_plan':{'queries':['a','b','c']}})
        self.assertIn('stage、symptom、page_type、tab_match',prompt)
        self.assertIn('extension_error',prompt)

    def test_prompt_requires_fresh_session_and_exact_search_on_same_native_tab(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'request_id':'r'})
        for phrase in ('每次新任务','打开任务专属标签','不关闭或改写既有标签','搜索框','逐字','首条查询','完全可见','复用当前任务的采集器弹窗','三组','旧任务','网址 slug','检查点'):
            self.assertIn(phrase,prompt)

class ResearchStagePromptTests(unittest.TestCase):
    def test_bound_plan_is_not_resubmitted(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt = research_prompt({'request_id':'r','action':'browse_research','collector_plan':{'queries':['a','b','c']}})
        self.assertNotIn('每次新任务先提交计划',prompt)
        self.assertIn('已绑定计划，禁止再次提交计划',prompt)

    def test_first_stage_requires_plan(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'request_id':'r','action':'browse_research'})
        self.assertIn('先提交研究计划',prompt)

    def test_image_phase_rebinds_only_to_restore_the_existing_gallery(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'request_id':'r','action':'collect_candidate_images','collector_plan':{'queries':['a','b','c']}})
        for step in ('打开当前合格商品图库', '确认当前任务与窗口', '打开任务专属标签', 'guard_active=true',
                     '保留原请求', 'gallery_manifests', '回传有序图库清单', 'image_saved'):
            self.assertIn(step, prompt)
        for search_action in ('第 1、2、3 组', 'Collect current search query', '切换到已绑定任务标签'):
            self.assertNotIn(search_action, prompt)
        self.assertNotIn('点击采集器“回传当前任务证据”', prompt)
        self.assertNotIn('调用 submit_staged', prompt)

    def test_bound_plan_checks_binding_before_any_new_tab(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt=research_prompt({'request_id':'r','action':'browse_research','collector_plan':{'queries':['a','b','c']}})
        self.assertIn('先调用回传桥 binding_status',prompt)
        self.assertIn('已有绑定时复用原 tab',prompt)
        self.assertIn('仅无绑定时',prompt)
        self.assertIn('回执数量不代表卡片采集进度',prompt)
        self.assertLess(prompt.index('先调用回传桥 binding_status'),prompt.index('仅无绑定时'))
        self.assertIn('会话变化时暂停',prompt)

class HomeRegistrationPromptTests(unittest.TestCase):
    def test_restart_recovery_uses_owned_window_controls(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt = research_prompt({'request_id':'r', 'action':'browse_research'})
        self.assertIn('准备专用采集窗口', prompt)
        self.assertIn('打开任务专属标签', prompt)
        self.assertNotIn('窗口登记后在 15 秒', prompt)

    def test_new_task_does_not_treat_unregistered_window_as_failure(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt = research_prompt({'request_id': 'r', 'action': 'browse_research'})
        self.assertIn('初始未登记是正常状态', prompt)
        self.assertIn('先提交研究计划', prompt)
        self.assertIn('登记尝试失败后才调用 window_blocked', prompt)
        self.assertNotIn('未登记时调用 window_blocked 并停止', prompt)
        self.assertNotIn('倒计时为 0 时调用 window_blocked', prompt)

    def test_control_page_precedes_platform_collector(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt = research_prompt({'request_id':'r','action':'browse_research'})
        self.assertIn('先打开专用窗口控制页', prompt)
        self.assertIn('控制页不依赖目标标签参数', prompt)
        self.assertIn('打开采集控制页', prompt)
        self.assertLess(prompt.index('先打开专用窗口控制页'), prompt.index('打开任务专属标签'))
        self.assertIn('不得在标记页打开平台采集器', prompt)
        self.assertNotIn('允许从目标平台首页登记窗口', prompt)

    def test_home_registration_precedes_search_and_receipts_are_not_progress(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt = research_prompt({'request_id':'r','action':'browse_research'})
        self.assertIn('先打开专用窗口控制页', prompt)
        self.assertIn('window_registration_failed', prompt)
        self.assertNotIn('completed 对应的下一条查询', prompt)

class ResearchBridgeStdinPromptTests(unittest.TestCase):
    def test_binding_example_uses_pipe_without_shell_heredoc(self):
        from optimization_worker.interactive_dispatcher import research_prompt
        prompt = research_prompt({'request_id':'r','action':'browse_research'})
        self.assertIn("printf '%s'", prompt)
        self.assertIn('禁止使用 heredoc', prompt)
        self.assertIn('{"operation":"binding_status","data":{}}', prompt)


class WaitingHandoffTests(unittest.TestCase):
    def test_waiting_handoff_survives_worker_journal_completion(self):
        store = Store()
        def runner(*args, **kwargs):
            store.action.update(state='waiting', reason='window_registration_failed', retired=True)
            return subprocess.CompletedProcess(args[0], 0)
        def probe(request):
            if store.action['state'] == 'waiting':
                raise ValueError('Active lease required')
            return 0
        with tempfile.TemporaryDirectory() as tmp:
            dispatcher = Dispatcher(Path(tmp) / 'journal.sqlite', store, runner=runner,
                                    host_probe=lambda: True, progress_probe=probe)
            self.assertEqual(dispatcher.tick(), 'progress')

    def test_unexplained_lost_lease_is_not_marked_finished(self):
        store = Store()
        def probe(request):
            if store.action.get('retired'):
                raise ValueError('Active lease required')
            return 0
        def runner(*args, **kwargs):
            store.action.update(retired=True)
            return subprocess.CompletedProcess(args[0], 0)
        with tempfile.TemporaryDirectory() as tmp:
            dispatcher = Dispatcher(Path(tmp) / 'journal.sqlite', store, runner=runner,
                                    host_probe=lambda: True, progress_probe=probe)
            with self.assertRaises(ValueError):
                dispatcher.tick()

class PreparedSearchTests(unittest.TestCase):
    def run_prepared(self, reply, platform='shein-us', gallery=False, request='r1'):
        store = Store()
        config = dict(platform=platform, strategy='shein-home-v1' if platform=='shein-us' else 'card-home-v4')
        payload = dict(collection_mode='card-only-v1', collection_config=config)
        store.action.update(context=dict(snapshot=dict(payload=payload)), collector_plan={'plan':{'queries':['pants']}})
        if gallery:
            store.action.update(state='candidate_images_pending', action='collect_candidate_images')
        calls, prompts = [], []
        class Bridge:
            request_id = request
            def call(self, req, op, data):
                calls.append((req, op, data))
                if isinstance(reply, Exception):
                    raise reply
                return reply
        def runner(cmd, **kw):
            prompts.append(kw['input'])
            return subprocess.CompletedProcess(cmd,0)
        with tempfile.TemporaryDirectory() as tmp:
            cfg = dict(home=tmp, cwd=tmp, computer_use_cwd=tmp)
            worker = Dispatcher(Path(tmp)/'journal', store, runner=runner, host_probe=lambda:True,
                                bridge_factory=lambda _:Bridge(), config=cfg)
            worker.tick()
        return calls, prompts

    def test_prepared_shein_status_is_prefetched_once(self):
        response = dict(accepted=True, binding=dict(anchor_required=False, next_operation='search_next',gallery_step=None))
        calls, prompts = self.run_prepared(response)
        self.assertEqual(calls, [('r1','binding_status',{})])
        self.assertIn('宿主已核实', prompts[0])
        self.assertNotIn('先读取 binding_status', prompts[0])
        self.assertEqual(self.run_prepared(response, request='wrong'), ([],[]))
        for bad in (dict(accepted=False), ValueError('stale lease'),
                    dict(accepted=True, binding=dict(next_operation='search_next', gallery_step={'stage':'image'}))):
            self.assertEqual(self.run_prepared(bad)[1], [])
        for opts in (dict(platform='mercado-libre-mx'),dict(gallery=True)):
            calls, prompts = self.run_prepared(response, **opts)
            self.assertFalse(calls)
            self.assertEqual(len(prompts),1)

class SearchFailureTests(unittest.TestCase):
    def test_search_failure_message(self):
        import json
        item = dict(type='command_execution', exit_code=1, status='failed',
                    command="python -m optimization_worker.research_bridge_socket <<'EOF'",
                    aggregated_output="zsh:1: can't create temp file for here document: operation not permitted\n")
        for outcome, data, expected in [
            (1, item, 'bridge_tempfile_denied'),
            ('timeout', item, 'bridge_tempfile_denied'),
            (0, item, 'bridge_tempfile_denied'),
            (0, dict(item, command="cat <<'EOF'"), 'search_progress_unconfirmed'),
            (0, dict(item, aggregated_output='SECRET '+item['aggregated_output']), 'search_progress_unconfirmed'),
            (0, dict(item, aggregated_output='x'*66000+item['aggregated_output']), 'search_progress_unconfirmed'),
            (0, dict(item, type='agent_message'), 'search_progress_unconfirmed'),
        ]:
            store = Store()
            store.action['context'] = dict(snapshot=dict(payload=dict(
                collection_mode='card-only-v1', homepage_selection={'selection_mode':'text_sales'},
                collection_config=dict(strategy='shein-home-v1', platform='shein-us'))))
            def runner(*args, **kwargs):
                kwargs['stdout'].write((json.dumps(dict(type='item.completed', item=data))+'\n').encode())
                if outcome == 'timeout':
                    raise subprocess.TimeoutExpired('codex', 5)
                return subprocess.CompletedProcess(args[0], outcome)
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp)/'journal'
                dispatcher = Dispatcher(path, store, runner=runner, host_probe=lambda:True)
                self.assertEqual(dispatcher.tick(), 'unknown')
                self.assertEqual(dispatcher.failure_diagnostic('r1')['code'], expected)
                self.assertNotIn(b'SECRET', path.read_bytes())

    def test_later_receipt_clears_stale_error(self):
        from optimization_worker.interactive_dispatcher import SearchDiagnostics
        diag = SearchDiagnostics()
        diag.command(dict(type='command_execution', command="python -m optimization_worker.research_bridge_socket <<EOF",
                          exit_code=1, aggregated_output="zsh:1: can't create temp file for here document: operation not permitted"))
        self.assertEqual(diag.reason, 'bridge_tempfile_denied')
        diag.receipt('binding_status')
        self.assertIsNone(diag.reason)
        diag.receipt('visual_batch_next')
        self.assertFalse(diag.searching)

    def test_optional_diagnostics_unavailable(self):
        import sqlite3
        from contextlib import closing
        store = Store()
        store.action['context'] = dict(snapshot=dict(payload=dict(
            collection_mode='card-only-v1', homepage_selection={'selection_mode':'text_sales'},
            collection_config=dict(strategy='shein-home-v1', platform='shein-us'))))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'journal'
            dispatcher = Dispatcher(path, store, runner=lambda *a,**k: subprocess.CompletedProcess([],0),
                                    host_probe=lambda:True)
            with closing(sqlite3.connect(path)) as db:
                db.execute('DROP TABLE invocation_diagnostics')
                db.execute('DROP TABLE invocation_telemetry')
            self.assertEqual(dispatcher.tick(), 'unknown')
            self.assertEqual(dispatcher.failure_diagnostic('r1')['code'], 'search_progress_unconfirmed')
            dispatcher.acknowledge_reconciliation('r1')
            dispatcher.runner = lambda *a,**k: subprocess.CompletedProcess([],1)
            self.assertEqual(dispatcher.tick(), 'unknown')
            self.assertEqual(dispatcher.failure_diagnostic('r1')['code'], 'process_nonzero')


class SetPrompt(unittest.TestCase):
    def test_set_prompt_no_length_instruction(self):
        from optimization_worker.interactive_dispatcher import direct_collection_prompt
        from test_homepage_profiles import set_policy
        payload=dict(collection_mode='card-only-v1',homepage_selection=set_policy(),
                     collection_config=dict(platform='shein-us',homepage_rounds=True,full_homepage=True))
        prompt=direct_collection_prompt(dict(context=dict(snapshot=dict(payload=payload))))
        self.assertIn('visual.rules',prompt)
        self.assertIn('womens_skirt_set',prompt)
        self.assertNotIn('有上装时比较袖长',prompt)

import json
import os
from unittest.mock import patch
from pathlib import Path
import unittest

from optimization_worker.interactive_dispatcher import direct_collection_prompt


def prompt(quick=False, mx=False, gallery=False):
    config = dict(platform='mercado-libre-mx' if mx else 'shein-us',
                  strategy='card-home-v4' if mx else 'shein-home-v1',
                  homepage_rounds=True, full_homepage=True)
    policy = dict(shortlist=dict(version='global-pool-v2'))
    if quick:
        policy['selection_mode'] = 'text_sales'
    payload = dict(collection_mode='card-only-v1', search_group_schema=5,
                   collection_config=config, homepage_selection=policy)
    action = dict(context=dict(snapshot=dict(payload=payload)), collector_plan={'queries':['dress']},
                  action='collect_candidate_images' if gallery else 'browse_research')
    return direct_collection_prompt(action).split('任务数据：', 1)[0]


@patch.dict(os.environ, SHEIN_VISUAL_NATIVE_SORT="1")
class SearchInstructions(unittest.TestCase):
    def test_marker_sort_order(self):
        for quick in (True, False):
            text = prompt(quick)
            keys = ('app.setValue(inputId, query)', 'app.click(searchButtonId)',
                    'Search results for', 'sort_page_ready', 'sort_value_checked',
                    'step.fragment', '打开采集扩展', '采集当前首页', 'search_term_save',
                    'ack_fragment', '确认 Worker 回执')
            start = text.index(keys[0])
            for key in keys:
                start = text.index(key, start) + len(key)
            for removed in ('binding.sort_handoff', 'bound_wait', 'state=switch', '请关闭弹窗等待核验'):
                self.assertNotIn(removed, text)

    def test_extension_identity_and_context(self):
        manifest = json.loads((Path(__file__).parents[1]/'shein_extension/manifest.json').read_text())
        for quick in (False, True):
            text = prompt(quick)
            self.assertIn(manifest['name'], text)
            self.assertIn('「'+manifest['action']['default_title']+'」', text)
            self.assertIn('0.10.13', text)
            self.assertIn('collector.html', text)
            self.assertIn('不选择 Collect SHEIN evidence', text)
            self.assertLess(text.index('sort_label'), text.index('step.fragment'))
            for token in ('校准','恒等映射','shein_native_hit_test','visual_uncalibrated','2原图像素'):
                self.assertNotIn(token, text)
            for token in ('await app.getScreenshot()', 'model_visible', 'model_missing', 'button_found',
                          'expand_start', 'menu_open', 'select_start', 'verify_mismatch', 'verified'):
                self.assertIn(token, text)
            for other in (prompt(quick,mx=True),prompt(quick,gallery=True)):
                for token in ('Most Popular','Top Rated','Sort By',manifest['name']):
                    self.assertNotIn(token, other)

    def test_confirmed_checkpoint_binds_before_reading_popup(self):
        for quick in (False, True):
            text = prompt(quick)
            self.assertNotIn('仅已暂停、已导出前缀全部确认', text)
            keys = ('start_batch=batch_index>0', 'Worker 已确认', '先设标记再查状态',
                    'sort_value_checked', 'step.fragment', '打开采集扩展',
                    'state=ready', 'running=false', 'count=offset=start_batch',
                    '采集当前首页')
            pos = 0
            for key in keys:
                pos = text.index(key, pos) + len(key)
            self.assertIn('回执不明先只读查状态', text)
            self.assertNotIn('先设标记再查状态', prompt(quick, mx=True))
            self.assertNotIn('先设标记再查状态', prompt(quick, gallery=True))

    def test_native_entry_and_address_repair_are_scoped_to_site_navigation(self):
        for quick in (False, True):
            text = prompt(quick)
            for token in ('super+t', 'super+l', 'app.paste("https://us.shein.com/")',
                          'https//us.shein.com/', '仅纠正一次', '禁止修改路径和查询参数',
                          '不依赖 getBrowser', 'session_id', 'write_stdin'):
                self.assertIn(token, text)
            self.assertNotIn('禁止编辑地址栏', text)
            self.assertNotIn('只通过窗口菜单定位普通 SHEIN 窗口', text)
            self.assertNotIn('super+t', prompt(quick, mx=True))
            self.assertNotIn('super+t', prompt(quick, gallery=True))

    def test_button_only_homepage_opens_search_once_before_filling(self):
        # #961 saw container Search and a button. #871 got a settable
        # combobox on a default results page only after the entry click.
        entry = 'await app.click(searchEntryId)'
        for quick in (False, True):
            with self.subTest(quick=quick):
                text = prompt(quick)
                before, fill, after = text.partition('await app.setValue(inputId, query)')
                self.assertTrue(fill)
                self.assertEqual(text.count(entry), 1)
                guard, click, follow = before.partition(entry)
                self.assertTrue(click)
                for condition in ('仅在美国站首页', '没有可编辑输入框', '唯一可用的 Search 按钮',
                                  '已有可编辑输入框时跳过入口'):
                    self.assertIn(condition, guard)
                for check in ('getAXState', '默认词', '不得重复点击入口', 'search_input_missing'):
                    self.assertIn(check, follow)
                self.assertNotIn('app.click(searchButtonId)', before)
                self.assertLess(after.index('完整 Value'), after.index('app.click(searchButtonId)'))
                self.assertNotIn(entry, prompt(quick, mx=True))
                self.assertNotIn(entry, prompt(quick, gallery=True))

    def test_stale_similar_tab_and_inline_search_field_value(self):
        # #961: a different tab contained an extra "slit". AX then returned
        # "48 搜索文本字段 (settable) <query>" without a literal Value: label.
        for quick in (False, True):
            with self.subTest(quick=quick):
                text = prompt(quick)
                before, submit, after = text.partition('await app.click(searchButtonId)')
                self.assertTrue(submit)
                self.assertLess(before.index('多词、少词或近似词均不匹配'), before.index('super+t'))
                check = before.split('await app.setValue(inputId, query)')[1]
                for token in ('搜索文本字段 (settable)', '同一输入框', '完整文本', 'Value:',
                              '新截图', '放大镜', '不得猜测'):
                    self.assertIn(token, check)
                self.assertIn('Search results for', after)

    def test_shein_search_replaces_and_checks_value_before_button_submit(self):
        for quick in (False, True):
            text = prompt(quick)
            steps = ('await app.setValue(inputId, query)', '完整 Value 与 query 逐字一致',
                     'await app.click(searchButtonId)', 'Search results for', '打开采集扩展')
            positions = [text.index(step) for step in steps]
            self.assertEqual(positions, sorted(positions))
            self.assertIn('禁止按回车', text)
            self.assertIn('旧词残留或内容不符时不得点击', text)
            self.assertIn('首次搜索、换词和纠错', text)
            self.assertIn('不得重复提交', text)
            self.assertIn('results_not_visible', text)
            self.assertIn('按钮缺失、不可用或不唯一时停止', text)
            site_search = text[text.index('首次搜索、换词和纠错'):positions[-1]]
            self.assertNotRegex(site_search, r'pressKey\(["\'](?:Return|Enter)["\']\)')
            self.assertNotIn(steps[0], prompt(quick, mx=True))
            self.assertNotIn(steps[0], prompt(quick, gallery=True))

    def test_missing_receiver_is_distinct_from_upgrade_or_unknown_delivery(self):
        for quick in (False, True):
            text = prompt(quick)
            self.assertIn('sort_receiver_missing', text)
            self.assertIn('仅刷新原标签一次', text)
            self.assertIn('无未决回执', text)
            self.assertIn('sort_extension_upgrade_required', text)

    def test_native_controls_before_image_fallback_in_both_modes(self):
        for quick in (False, True):
            text = prompt(quick)
            self.assertLess(text.index('sort_page_ready'), text.index('click(id)'))
            self.assertLess(text.index('click(id)'), text.index('click([x,y])'))
            for token in ('ax_target', 'image_target', 'app.pressKey("space")',
                          '菜单明确关闭', '组合框 (settable) Sort By', '焦点', '选择最多一次', '不得补点'):
                self.assertIn(token, text)
            for old in ('禁止用控件编号定位', '未看到可用图立即停手', '仅限 macOS Chrome 2×'):
                self.assertNotIn(old, text)

    def test_same_search_in_both_modes(self):
        from test_homepage_flow import Flow
        from optimization_worker.shein_homepage import instructions
        common = []
        for quick in (False, True):
            flow = Flow()
            self.addCleanup(flow.doCleanups)
            case = flow.make('global-pool-v2',quick=quick)
            step = case.step()
            self.assertTrue(step['fragment'].startswith('#codex-term='))
            self.assertIn('step.fragment',prompt(quick))
            self.assertIn('不得重新触发采集', prompt(quick))
            self.assertNotIn('search_term_pending',prompt(quick))
            text = prompt(quick)
            self.assertEqual(text.count(instructions()), 1)
            common.append((text.split(instructions())[0], [step[k] for k in
               ('query','query_index','protocol','sort_code','sort_label','batch_index')]))
        self.assertEqual(common[0], common[1])
        self.assertEqual(common[0][1][1:], [0,'homepage-continuous-v1','popular','Most Popular',0])

    def test_menu_and_inactive_marker_do_not_authorize_capture(self):
        text = prompt()
        for token in ('sort_native_menu_unopened', 'sort_unconfirmed', 'sort_refresh_unconfirmed',
                      'sort_wrong_page', 'homepage_controls_missing', '重放原文件',
                      'search_term_save', '最多一次', '采集当前首页', '准备就绪', '其他业务片段', '15 秒'):
            self.assertIn(token, text)

    def test_terminal_receipt_can_supply_next_sort(self):
        for quick in (False,True):
            text = prompt(quick)
            self.assertTrue('search_next 或 search_term_save' in text)
            self.assertTrue('非终止分片' in text)

    def test_large_packets_never_go_in_shell_arguments(self):
        from optimization_worker.interactive_dispatcher import bridge_instructions
        text = bridge_instructions(search=True)
        self.assertTrue('小型控制消息' in text)
        self.assertTrue('原文件重定向' in text)

class DirectSort(unittest.TestCase):
    @patch.dict(os.environ, SHEIN_VISUAL_NATIVE_SORT="1")
    def test_native_only(self):
        for quick in (True, False):
            text = prompt(quick)
            self.assertLess(text.index('sort_value_checked'), text.index('step.fragment'))
            for old in ('切换排序并采集首页','交给原生控件','needs_native','can_take_over'):
                self.assertNotIn(old,text)
            for old in ('native-sort-v3','grant=true','native_active','owner','attempt','开始原生排序',
                        'cancelNative','startNative','beginVerified','binding.sort_context','仅复核排序'):
                self.assertNotIn(old,text.replace('attempt_id',''))
            self.assertIn('sort_action_unconfirmed',text)
            self.assertNotIn('否则点击组合框', text)

    @patch.dict(os.environ, {'SHEIN_VISUAL_NATIVE_SORT':'1'})
    def test_auto_runbook(self):
        for quick in (False,True):
            text=prompt(quick)
            for obsolete in ('remaining_ms','原始 90 秒','最多观察 2 秒','准备最多 5 秒','每一步优先','仅用控件'):
                self.assertNotIn(obsolete,text)
            self.assertIn('每次网页鼠标动作',text)
            self.assertLess(text.index('sort_page_ready'),text.index('await app.getScreenshot()'))
            for token in ('marker_checked','popup_ready','sort_target_changed','term_marker_mismatch'):
                self.assertIn(token,text)
            self.assertLess(text.index('click([x,y])'),text.index('step.fragment'))
            self.assertNotIn('自动关闭',text)
            self.assertIn('原窗口的活动标签',text)
            for token in ('0.10.13','新截图','不得重选','确认 Worker 回执',
                          'cache_acknowledged','menu_closed',
                          'button_ambiguous','model_visible','零点击','macOS Chrome','原图','不得补点','已展开不点触发器'):
                self.assertIn(token,text)
            for other in (prompt(quick,mx=True),prompt(quick,gallery=True)):
                self.assertNotIn('visual-native-v1',other)
                self.assertNotIn('visual_both',other)

    @patch.dict(os.environ, {'SHEIN_VISUAL_NATIVE_SORT':'0'})
    def test_no_screenshot_navigation(self):
        for quick in (True, False):
            text = prompt(quick)
            for token in ('暂停新排序','sort_native_unavailable','只读复核'):
                self.assertIn(token, text)

class SortBinding(unittest.TestCase):
    def test_only_active_run_is_attested(self):
        import sqlite3
        from contextlib import closing
        from test_homepage_flow import Flow
        for quick in (False,True):
            flow=Flow()
            self.addCleanup(flow.doCleanups)
            case=flow.make('global-pool-v2',quick=quick)
            status=lambda:case.bridge.call(case.id,'binding_status',{})['binding'].get('sort_context')
            self.assertIsNone(status())
            a=case.step()
            def expected(step):
                return dict(term_id=step['term_id'], query_index=step['query_index'],
                            sort_code=step['sort_code'], offset=step['batch_index'],
                            lease_epoch=case.claim['lease_epoch'])
            self.assertEqual(status(),expected(a))
            epoch=case.claim['lease_epoch']
            with patch.dict(case.claim, lease_epoch=epoch+1):
                self.assertIsNone(status())
            with patch('time.time',return_value=10**11):
                self.assertIsNone(status())
            b=flow.send(case,a,600)
            self.assertEqual(status(),expected(b))
            self.assertNotEqual(a['term_id'],b['term_id'])
            with closing(sqlite3.connect(case.path)) as db,db:
                db.execute('UPDATE shein_term_runs SET confirmed=1 WHERE term_id=?',(b['term_id'],))
            self.assertIsNone(status())
            with case.store._db() as db:
                row=case.store._get(db,case.id)
                row['retired']=True
                case.store._put(db,row)
            self.assertIsNone(status())

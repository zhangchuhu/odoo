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


class SearchInstructions(unittest.TestCase):
    def test_extension_identity_and_context(self):
        manifest = json.loads((Path(__file__).parents[1]/'shein_extension/manifest.json').read_text())
        for quick in (False, True):
            text = prompt(quick)
            self.assertIn(manifest['name'], text)
            self.assertIn('「'+manifest['action']['default_title']+'」', text)
            self.assertIn('0.6.0', text)
            self.assertIn('collector.html', text)
            self.assertIn('不选择 Collect SHEIN evidence', text)
            self.assertLess(text.index('sort_label'), text.index('开始原生排序'))
            for other in (prompt(quick,mx=True),prompt(quick,gallery=True)):
                for token in ('Most Popular','Top Rated','Sort By',manifest['name']):
                    self.assertNotIn(token, other)

    def test_same_search_in_both_modes(self):
        from test_homepage_flow import Flow
        from optimization_worker.shein_homepage import instructions
        common = []
        for quick in (False, True):
            flow = Flow()
            self.addCleanup(flow.doCleanups)
            case = flow.make('global-pool-v2',quick=quick)
            step = case.step()
            self.assertIn(step['term_id'],step['fragment'])
            self.assertTrue(step['fragment'].endswith('~homepage~sort=popular'))
            text = prompt(quick)
            self.assertEqual(text.count(instructions()), 1)
            common.append((text.split(instructions())[0], [step[k] for k in
               ('query','query_index','protocol','sort_code','sort_label','batch_index')]))
        self.assertEqual(common[0], common[1])
        self.assertEqual(common[0][1][1:], [0,'homepage-continuous-v1','popular','Most Popular',0])

    def test_menu_and_inactive_marker_do_not_authorize_capture(self):
        text = prompt()
        for token in ('sort_native_menu_unopened', 'sort_unconfirmed', 'sort_refresh_unconfirmed',
                      'term_marker_mismatch', 'homepage_controls_missing', 'search_term_pending',
                      'search_term_save', '最多一次', '原生控件', '20 秒'):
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

class SortHandoff(unittest.TestCase):
    def test_native_only(self):
        for quick in (True, False):
            text = prompt(quick)
            self.assertLess(text.index('完整 fragment'), text.index('开始原生排序'))
            for old in ('切换排序并采集首页','交给原生控件','needs_native','can_take_over'):
                self.assertNotIn(old,text)
            self.assertLess(text.index('native_active'), text.index('仅复核排序'))
            for token in ('native-sort-v2', 'grant=true', 'controls-v1', 'attempt',
                          'sort_action_unconfirmed', 'hover_unavailable', '90 秒', '300 毫秒', '2 秒'):
                self.assertIn(token, text)
            self.assertNotIn('否则点击组合框', text)

    @patch.dict(os.environ, {'SHEIN_VISUAL_NATIVE_SORT':'1'})
    def test_visual_native_only_after_grant(self):
        for quick in (False,True):
            text=prompt(quick)
            self.assertNotIn('禁止截图判位',text)
            self.assertLess(text.index('native_active'),text.index('click([x,y])'))
            for token in ('visual-native-v1','0.6.0','新截图','不得重选','remaining_ms',
                          '未选择，记录阻塞','visual_uncalibrated','visual_menu_unopened',
                          'visual_ambiguous','visual_both','本次原生操作已授权','macOS Chrome 2× 默认缩放','恒等映射','原图','不得补点','已展开不点触发器'):
                self.assertIn(token,text)
            for other in (prompt(quick,mx=True),prompt(quick,gallery=True)):
                self.assertNotIn('visual-native-v1',other)
                self.assertNotIn('visual_both',other)

    @patch.dict(os.environ, {'SHEIN_VISUAL_NATIVE_SORT':'0'})
    def test_no_screenshot_navigation(self):
        for quick in (True, False):
            text = prompt(quick)
            for token in ('禁止截图判位', '已展开不点触发器', '菜单消失', '只读复核', '不得重选'):
                self.assertIn(token, text)

"""Only protocol-owned messages may appear in the retry summary."""
PAGE_REASONS = {
    'sort_binding_conflict': '搜索页与任务不匹配，未执行排序',
    'sort_focus_timeout': '搜索窗口未恢复前台，未执行排序',
    'sort_target_changed': '搜索窗口或标签已切换，未执行排序',
    'extension_identity_unverified': '未能确认正式版 SHEIN 采集扩展',
    'extension_version_unsupported': '已核实扩展版本不支持首页排序',
    'sort_menu_unopened': '未展开 Sort By 菜单',
    'sort_native_unavailable': '原生排序控件不可用',
    'sort_native_menu_unopened': '扩展及原生控件均未展开排序菜单',
    'sort_action_unconfirmed': '已操作排序，结果待核实',
    'sort_unconfirmed': '当前选中排序未达到任务要求',
    'sort_refresh_unconfirmed': '排序已切换，未确认商品列表刷新',
    'term_marker_mismatch': '当前标签未识别任务标记',
    'homepage_controls_missing': '任务标记已核对，首页采集控件仍不可用',
}
DISPATCH_REASONS = {
    'bridge_tempfile_denied': '查询或提交进度时创建临时文件被拒绝',
    'search_progress_unconfirmed': '本轮未取得进度回执，原因未确认',
}


def retry_message(previous):
    summary = '连续两次自动重试仍未完成，处理原因后可恢复原任务。'
    if previous in DISPATCH_REASONS.values() or previous in PAGE_REASONS.values():
        return summary + previous + '。'
    return summary

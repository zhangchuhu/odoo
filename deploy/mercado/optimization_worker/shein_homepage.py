"""Native SHEIN search instructions shared by both candidate selection modes."""
from pathlib import Path


def instructions() -> str:
    extension = Path(__file__).resolve().with_name('shein_extension')
    return (
        '以 search_next 或 search_term_save 最新有效回执为准。仅在 protocol=homepage-continuous-v1、stage=search 且带 sort_code 时按以下流程操作。非终止分片只对账和续传，不得重新触发采集。终止回执直接给出新排序或新词时按新步骤核验。'
        '以当前回执指定的词、排序和起始批次为准。每词只采第 1 页，先 Most Popular，再 Top Rated。'
        '禁止采 Recommend，已完成的排序不重采。'
        '在 Chrome 扩展管理界面核对已启用的「SHEIN 运营中心绑定版采集器」，'
        f'加载目录为 {extension}（~ 表示用户主目录），版本至少 0.5.0。'
        '本次会话记住核实的扩展 ID，只选对应的「SHEIN 运营中心绑定版」，'
        '不选择 Collect SHEIN evidence。身份不唯一或版本无法核实则报告 extension_identity_unverified。'
        '确证低版本报告 extension_version_unsupported。此时不要打开采集弹窗。'
        '同词续采先核对原任务标签。已触发采集或回执不明先只读查状态，禁止重触发。'
        '在 SHEIN 美国站核对搜索标题与 query 和第 1 页。词或页错误时用原词重新定位最多一次。'
        '读 Sort By 组合框的当前值。已经是 sort_label 则直接复核。否则点击组合框，再读展开菜单，'
        '精确选择 sort_label，菜单里有该选项不能证明已选中。未展开时重新定位可见下拉箭头再试最多一次，'
        '仍未展开报告 sort_menu_unopened。截图失败但可核实页面和控件时用原生控件。'
        '禁止盲点、猜按键次数或拼排序 URL。选择后重读当前值，值不符报告 sort_unconfirmed。'
        '等待列表刷新稳定，不重复点击。扩展取证时仍需通过 20 秒排序刷新校验，'
        '无法确认刷新报告 sort_refresh_unconfirmed。'
        '在同一结果标签保留路径和查询参数，只替换为当前步骤返回的完整 fragment，不拼接或复用旧值。'
        '然后打开已核实的扩展，核对 homepage-continuous-v1 与「采集当前首页」。'
        '普通 collector.html 面板表示未进入任务上下文，不能用来判断版本。'
        '不点普通连接或 Begin collection 按钮。核对当前标签和标记，确认未触发时重新应用标记最多一次。'
        '标记不匹配报告 term_marker_mismatch，标记正确但缺控件报告 homepage_controls_missing。'
        '仅确证版本过低或后台协议明确不兼容才提示更新或重载。'
        '确认本轮未开始才点击「采集当前首页」一次，保持标签不变，等待连续滚动并按序提交全部分片。'
        '首页采集期间不做视觉、不翻页。保留 diagnostic，只有页尾或明确无结果才能结束该页。'
        '按 search_term_pending 和 search_term_save 协议对账，仅补缺失批次。'
        '只有对应 term_id 的终止回执与最终批次数一致才确认扩展缓存。'
        '两页完成后按回执继续，禁止提前入库。paused 时停止。'
        '上述首页故障仅在确认无未决写入时报告，示例 '
        '{"operation":"page_blocked","data":{"code":"page_unreadable","diagnostic":{"stage":"search",'
        '"symptom":"sort_unconfirmed","page_type":"search","tab_match":"yes"}}}。'
        '替换为已核实的 symptom、实际 page_type (search 或 extension) 与 tab_match (yes/no/unknown)。'
        '只有 accepted=true 才算已登记暂停。登录、验证码、失联和用户干预沿用专用流程。'
    )

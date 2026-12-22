"""Native SHEIN search instructions shared by both candidate selection modes."""
import os
from pathlib import Path


_SITE_SEARCH = (
    '首次搜索、换词和纠错均按以下顺序逐步执行。仅地址栏导航可按 Return，站内搜索禁止按回车（Enter 或 Return），忽略联想。'
    '用 getAXState 定位唯一可见的站内搜索输入框，执行 await app.setValue(inputId, query) 替换全部旧词，不粘贴或追加。'
    '单独重新读取 getAXState，核对输入框的完整 Value 与 query 逐字一致，不能用占位符或部分匹配代替。'
    '旧词残留或内容不符时不得点击，可重新定位后用 setValue 纠正并复核一次，仍不一致则停止。'
    '核对通过后，从最新控件树定位同一搜索框关联的唯一可用 Search 按钮，单独执行 await app.click(searchButtonId) 一次。按钮缺失、不可用或不唯一时停止。'
    '等待页面加载稳定，重新读取结果标题 Search results for，核对引号内完整词与 query 一致（仅忽略大小写及空白差异），'
    '同时核对结果网址的搜索词和第 1 页。复用已有结果页也必须通过相同核验，匹配时无需再次搜索。'
    '输入框变化不能证明结果已更新。点击后结果不明或标题仍不匹配时不得重复提交，不绑定、不排序。'
    '无未决操作时按实际情况报告 page_unreadable，输入框缺失用 search_input_missing，无法确定 Search 按钮用 homepage_controls_missing，未确认结果用 results_not_visible。'
)


_DIRECT_SORT = (
    '每次网页鼠标动作或按键前确认原普通窗口、标签、词、首页、前台和无遮挡。只操作已核准的排序控件。'
    '等待、滚动、切换菜单或界面变化后废弃旧编号和旧图。操作后用 getAXState 复核，加载或动画期间等待状态稳定。'
    '按实际观察逐行独立报告 SHEIN_SORT:事件名，不向网页输入诊断标记，不输出坐标或页面内容。'
    '优先用最新 getAXState 定位唯一可见可用的 Sort By 组合框、当前值和关联菜单。'
    '控件明确报 ax_target，用原生 app.click(id)，无需截图或特定缩放。'
    '若控件树缺少定位信息，可在动作前用同一 macOS Chrome 窗口的新截图辅助，禁止猜测或在证据冲突时操作。'
    '取图前报 capture_start，单独调用 await app.getScreenshot()。实际看到清晰图才报 model_visible，'
    '只有工具成功、字节或文字报 model_missing，模糊或无法读图报 model_unreadable。'
    '仅在看清唯一目标且无遮挡时报 image_target，使用最新原图坐标 click([x,y])。两种方式都无法确认就停止。'
    '报告 button_found、button_missing 或 button_ambiguous。已达目标零点击并报 already_selected。已展开不点触发器。'
    '未展开报 expand_start，单独点击组合框或清晰箭头一次，报告 expand_sent 或 expand_failed。'
    '只获焦不算展开。仅在点击成功、页面稳定、菜单明确关闭、焦点仍在同一 Sort By 选择控件时，'
    '例如焦点行为“组合框 (settable) Sort By”且当前值为排序项，settable 本身不代表正在编辑文本。此时可'
    '报 space_start，单独调用 await app.pressKey("space") 一次，报 space_sent 或 space_failed 并立即复核。'
    '编辑框、焦点不明或菜单状态未知不得按键。点击或按键报错、结果未知不得补点或换方式重试。'
    '仅在展开列表中实际看到选项才报 menu_open。稳定未开报 menu_closed，无法核实报 menu_unknown。'
    '保持菜单活动，重新读取控件树或取新图，报告 option_found、option_missing 或 option_ambiguous。'
    '仅当关联菜单中目标唯一、可见、可用、无遮挡且文字完整匹配 sort_label 时报告 select_start，'
    '按上述定位方式单独点击目标，报告 select_sent 或 select_failed。选择最多一次，不按行号推算。'
    '用户干预、失焦、遮挡或验证页立即停手。无可靠定位报 sort_native_unavailable，'
    '确认未展开报 sort_native_menu_unopened。选择结果不明时仅查采集进度和回执，不得重选。'
    '核对控件实际值和商品列表，等待中报 verify_pending，值不符报 verify_mismatch，列表未刷新报 verify_stale，无法确认报 verify_unknown。'
    '只按实际可见结果报告 verified、first_batch、terminal，诊断标记不能作为采集凭证。'
)


def instructions() -> str:
    if os.environ.get('SHEIN_VISUAL_NATIVE_SORT') != '1':
        return ('SHEIN 原生排序开关关闭，暂停新排序，禁止开始、展开、选择或启动采集。'
                '只读复核已有回执，保留未决操作。无在途写入时以 search 阶段 page_unreadable、'
                'symptom=sort_native_unavailable 报告暂停。')
    extension = Path(__file__).resolve().with_name('shein_extension')
    return (
        '以 search_next 或 search_term_save 最新有效回执为准。仅在 protocol=homepage-continuous-v1、stage=search 且带 sort_code 时按以下流程操作。非终止分片先对账和续传，不得重新触发采集。仅已暂停、已导出前缀全部确认且无在途分片时，按最新 search_next 的批号和锚点从断点续采。终止回执直接给出新排序或新词时按新步骤核验。'
        '以当前回执指定的词、排序和起始批次为准。每词只采第 1 页，先 Most Popular，再 Top Rated。'
        '禁止采 Recommend，已完成的排序不重采。'
        '根据已核实的扩展信息和当前工具栏核对已启用的「SHEIN 运营中心绑定版采集器」，'
        f'加载目录为 {extension}（~ 表示用户主目录），版本 0.10.0，协议 marker-sort-v1。可沿用已核实的部署信息，排序前不打开采集弹窗。'
        '本次会话记住核实的扩展 ID，只选对应的「SHEIN 运营中心绑定版」，'
        '不选择 Collect SHEIN evidence。身份不唯一或版本无法核实则报告 extension_identity_unverified。'
        '确证低版本报告 extension_version_unsupported。此时不要打开采集弹窗。'
        '同词续采先核对原任务标签。已触发采集或回执不明先只读查状态，禁止重触发。'
        '仅当已分配搜索、本轮尚未排序和采集且无未决操作时导航。下一排序优先复用上一轮已确认的同词首页。不依赖 getBrowser、createBrowserTab 或标签枚举接口。'
        '先核对普通窗口。已有唯一匹配的 SHEIN 首页结果标签则直接复用，同词多个标签暂停。'
        '无匹配时在普通窗口用 app.pressKey("super+t") 新建任务标签，确认新标签后用 app.pressKey("super+l") 定位地址栏，'
        '用 app.paste("https://us.shein.com/") 粘贴首页网址再按 Return，不用 typeText 输入网址。'
        '核实实际网址。若本轮新标签明确显示 https//us.shein.com/ 等输入错误，仅纠正一次，重新选中地址栏粘贴完整首页网址并核对。'
        '无关标签、跳转异常、权限拒绝或结果不明不得改写。通过 getAXState 核对原普通窗口、任务标签和 SHEIN 美国站地址。'
        f'{_SITE_SEARCH}'
        '禁止保存或上传定位图、坐标或控件树。禁止估点、按屏幕倍数猜坐标、盲按方向键、拼排序 URL 或重复刷新。'
        '遗留弹窗仅查状态和对账。标题、网址、首页和当前轮次核实后报告 SHEIN_SORT:sort_page_ready。'
        'Codex 直接操作排序，先记下原值与首批商品。'
        f'{_DIRECT_SORT}'
        '操作结果不明报 sort_action_unconfirmed，值不符报 sort_unconfirmed，列表未刷新报 sort_refresh_unconfirmed。'
        '仅在原标签仍匹配、当前选中值等于 sort_label、加载结束且列表稳定后报 SHEIN_SORT:sort_value_checked。'
        '若切换了排序还须看到列表变化、替换或重新加载完成。已选中无需重选。'
        '这时才在原标签地址栏保留真实结果网址，遇其他业务片段立即停手，仅将空片段或已核实的本任务片段替换为最新 step.fragment（#codex-term= 开头），'
        '禁止修改路径和查询参数。粘贴完整网址，核对后仅地址栏按 Return。重新核对完整标记、标题、词、首页和当前排序，'
        '标记不符报 term_marker_mismatch，页面错误 sort_wrong_page 或换页报 sort_target_changed。核实后报 SHEIN_SORT:marker_checked。'
        '从工具栏打开采集扩展，普通 collector.html 只读提示不代表任务就绪。若弹窗空白，每秒只读一次，最多等 15 秒，超时先对账。核对轮次 ID、词、目标排序、起始批次、版本和准备就绪，报 SHEIN_SORT:popup_ready。'
        '仅就绪且本轮尚未启动时单击「采集当前首页」一次，报 begin_sent。重开只刷新状态，正在采集时等待。'
        '仅明确 sort_receiver_missing 时报告 receiver_missing，确认本轮未启动、无未决回执或写入、原标签唯一且无阻塞，'
        '才能关闭弹窗仅刷新原标签一次。报 receiver_retry，从核对标题、排序和本轮标记重新开始。'
        '再次失败、弹窗不可用报 homepage_controls_missing，sort_extension_upgrade_required 报 extension_version_unsupported。'
        '点击或写入结果不明先只读查询 binding_status、弹窗状态和已保存文件，不重启、不刷新、不换词。仅确认原写入已结束且回执丢失时，按原轮次和批次重放原文件取回回执。'
        '首页采集期间不做商品视觉评分、不翻页。保留 diagnostic，只有页尾或明确无结果才能结束该页。'
        '按序将已导出的原文件提交 search_term_save，仅补缺失批次。'
        '核实 Worker 接受本轮终止回执、term_id 和最终批次数一致后报告 SHEIN_SORT:receipt_confirmed。'
        '先用该回执的 ack_fragment（#codex-term-ack=）替换原结果页片段，核对后重开同一扩展点击「确认 Worker 回执」，'
        '确认缓存已应答后报 SHEIN_SORT:cache_acknowledged。未确认不得清缓存。不使用下一轮的 ID 确认上一轮。'
        '两页完成后按回执继续，禁止提前入库。paused 时停止。'
        '上述首页故障仅在确认无未决写入时报告，示例 '
        '{"operation":"page_blocked","data":{"code":"page_unreadable","diagnostic":{"stage":"search",'
        '"symptom":"sort_unconfirmed","page_type":"search","tab_match":"yes"}}}。'
        '替换为已核实的 symptom、实际 page_type (search 或 extension) 与 tab_match (yes/no/unknown)。'
        '只有 accepted=true 才算已登记暂停。登录、验证码、失联和用户干预沿用专用流程。'
    )

"""Native SHEIN search instructions shared by both candidate selection modes."""
import os
from pathlib import Path


_VISUAL_HANDOFF = (
    '仅限 macOS Chrome 2× 普通窗口，90% 或 100% 页面缩放。'
    '每次网页鼠标动作前核实仍是同一窗口、标签和搜索页。'
    '等待、滚动或页面变化后废弃旧图，核对窗口、标签、词、页码、焦点、缩放和遮挡，重新取图。'
    '排序诊断用独立消息，每个事件一行 SHEIN_SORT:事件名，只报实际观察，不在网页输入，不输出坐标或页面内容。'
    '每次取图前报告 SHEIN_SORT:capture_start，单独调用 await app.getScreenshot() 让工具直接返回图片。'
    '只有本轮实际看到清晰的新截图才报告 model_visible。仅有工具成功、字节、文字或控件树时报告 model_missing，'
    '图像空白、模糊、被遮挡或无法读图时报告 model_unreadable。未看到可用图立即停手。'
    '按原图识别 Sort By、当前值、箭头，报告 button_found、button_missing 或 button_ambiguous。'
    '禁止用控件编号定位、试点或盲按键。按工具要求在动作后 getAXState 核实状态。'
    '已达目标零点击并报告 already_selected，已展开不点触发器。仅用同一应用窗口的最新截图原图坐标 click([x,y])。'
    '未展开先报告 expand_start，再单独用原生鼠标点唯一箭头内部一次，避开输入框和边框，报告 expand_sent 或 expand_failed。'
    '全程串行，一次展开、一次选择，动作前记为已用，工具报错不得补点。'
    '新图明确可见菜单选项才报告 menu_open。只获焦不算展开。稳定未开报 menu_closed，无法核实报 menu_unknown。'
    '菜单打开保持活动，先不回弹窗。按展开后的新截图确认目标，报告 option_found、option_missing 或 option_ambiguous。'
    '仅当目标唯一、可见、可用、无遮挡且文字完整匹配时报告 select_start，单独原生点击文字中心一次，'
    '报告 select_sent 或 select_failed。禁止按行号推算。动画或加载中按状态变化复核，禁止空转。'
    '用户干预、失焦、遮挡或验证页立即停手。缺可用图或目标不唯一报 sort_native_unavailable，'
    '确认未展开报 sort_native_menu_unopened。选择结果不明时仅查采集进度和回执，不得重选。'
    '等待扩展自动核验，等待中报 verify_pending，值不符报 verify_mismatch，列表未刷新报 verify_stale，无法确认报 verify_unknown。'
    '只按实际可见结果报告 verified、first_batch、terminal，诊断标记不能作为采集凭证。'
)


def instructions() -> str:
    if os.environ.get('SHEIN_VISUAL_NATIVE_SORT') != '1':
        return ('SHEIN 视觉鼠标开关关闭，暂停新排序，禁止开始、展开、选择或启动采集。'
                '只读复核已有回执，保留未决操作。无在途写入时以 search 阶段 page_unreadable、'
                'symptom=sort_native_unavailable 报告暂停。')
    extension = Path(__file__).resolve().with_name('shein_extension')
    return (
        '以 search_next 或 search_term_save 最新有效回执为准。仅在 protocol=homepage-continuous-v1、stage=search 且带 sort_code 时按以下流程操作。非终止分片先对账和续传，不得重新触发采集。仅已暂停、已导出前缀全部确认且无在途分片时，按最新 search_next 的批号和锚点从断点续采。终止回执直接给出新排序或新词时按新步骤核验。'
        '以当前回执指定的词、排序和起始批次为准。每词只采第 1 页，先 Most Popular，再 Top Rated。'
        '禁止采 Recommend，已完成的排序不重采。'
        '根据已核实的扩展信息和当前工具栏核对已启用的「SHEIN 运营中心绑定版采集器」，'
        f'加载目录为 {extension}（~ 表示用户主目录），版本至少 0.9.1。'
        '本次会话记住核实的扩展 ID，只选对应的「SHEIN 运营中心绑定版」，'
        '不选择 Collect SHEIN evidence。身份不唯一或版本无法核实则报告 extension_identity_unverified。'
        '确证低版本报告 extension_version_unsupported。此时不要打开采集弹窗。'
        '同词续采先核对原任务标签。已触发采集或回执不明先只读查状态，禁止重触发。'
        '在 SHEIN 美国站核对搜索标题与 query 和第 1 页。词或页错误时用原词重新定位最多一次。'
        '通过 cua.getApp("Google Chrome") 读取当前普通窗口的原生控件树，核对标签和地址栏。'
        '禁止保存或上传定位图、坐标或控件树。禁止估点、按屏幕倍数猜坐标、盲按方向键、拼排序 URL 或重复刷新。'
        '保持原始搜索网址不变。禁止编辑地址栏、粘贴任务标记或用搜索引擎提交任务信息。'
        '在该标签从工具栏打开上述扩展一次。普通 collector.html 只读提示不代表任务就绪。'
        '扩展向 Worker 获取当前轮次并自动绑定。若提示多个同词结果页或绑定失败，停止操作，不要关闭其他标签。'
        '若弹窗提示绑定失败，报告 SHEIN_SORT:binding_failed。确认尚未执行排序时，页面不符 sort_wrong_page 或绑定冲突报 sort_binding_conflict，'
        '明确切窗、换页、文档变化报 sort_target_changed，缺控件报 homepage_controls_missing。'
        '仅本轮首次显示“已绑定 · 目标”且目标与 sort_label 完全匹配并提示“请关闭弹窗等待核验”时，'
        '关闭弹窗，报告 SHEIN_SORT:popup_closed。调用 binding_status，核对 binding.sort_handoff 的 term_id、offset、sort_code 与当前轮次一致，offset 对应 start_batch。'
        '若 state 为 bound_wait 或 waiting_focus，等待 3 秒后仅再只读查一次。仅 state=switch 且原窗口原标签在前台时，'
        '报告 SHEIN_SORT:handoff_ready，重新截图定位。verifying 或 collecting 等待自动采集，不操作鼠标。'
        'blocked 时按 reason 停止。监听建立前 sort_changed 按 sort_target_changed、sort_ambiguous 按 homepage_controls_missing 处理。未点击且确认为 sort_focus_timeout 时报告 SHEIN_SORT:focus_timeout 并以 sort_focus_timeout 暂停。'
        '未点击时 sort_target_changed、sort_binding_conflict 分别报告 SHEIN_SORT:target_changed、SHEIN_SORT:binding_conflict。'
        '状态缺失、仍等待或回执不明时停止并保留断点，不推断已点击，不重开弹窗，不手动启动。'
        '显示正在核验或正在采集则无需点击网页，关闭弹窗等待自动采集。已选中零点击。'
        '重开仅查看进度，不能重复操作。暂停或失败时保留断点，禁止自行改排序。'
        f'{_VISUAL_HANDOFF}'
        '操作结果不明报 sort_action_unconfirmed，值不符报 sort_unconfirmed，列表未刷新报 sort_refresh_unconfirmed。'
        'blocked 或无法核实时停止。collecting 不再启动，保持标签不变，等待连续滚动并按序提交全部分片。'
        '首页采集期间不做商品视觉评分、不翻页。保留 diagnostic，只有页尾或明确无结果才能结束该页。'
        '按 search_term_pending 和 search_term_save 协议对账，仅补缺失批次。'
        '核对终止回执和最终批次数。扩展自动确认缓存，不手动输入回执或改网址。'
        '两页完成后按回执继续，禁止提前入库。paused 时停止。'
        '上述首页故障仅在确认无未决写入时报告，示例 '
        '{"operation":"page_blocked","data":{"code":"page_unreadable","diagnostic":{"stage":"search",'
        '"symptom":"sort_unconfirmed","page_type":"search","tab_match":"yes"}}}。'
        '替换为已核实的 symptom、实际 page_type (search 或 extension) 与 tab_match (yes/no/unknown)。'
        '只有 accepted=true 才算已登记暂停。登录、验证码、失联和用户干预沿用专用流程。'
    )

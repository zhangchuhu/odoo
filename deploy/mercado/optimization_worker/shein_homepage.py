"""Native SHEIN search instructions shared by both candidate selection modes."""
import os
from pathlib import Path


_VISUAL_HANDOFF = (
    '仅限已校准的 macOS Chrome 2× 普通窗口，90% 或 100% 页面缩放。'
    '每次网页鼠标动作前和 beginVerified 前都重新调用 binding_status({})，须与授权前相同且与最新步骤一致。'
    '等待、滚动或页面变化后废弃旧图，核对窗口、标签、词、标记、页码、焦点、缩放和遮挡，重新取图。'
    '直接从 getScreenshot 新截图识别 Sort By、当前值、箭头和菜单。禁止用控件编号定位、试点或盲按键。'
    '按工具要求在动作后 getAXState 核实状态，避免反复扫描整页。截图失败或位置不确定就停手。'
    '已达目标零点击，已展开不点触发器。未展开仅在同标签原生 move 和该标签截图已独立校准时优先悬停一次。'
    '否则只用已校准应用窗口原图 click([x,y]) 点箭头内部一次，避开输入框和边框。不得混用窗口和标签坐标。'
    '全程串行，一次展开、一次选择，动作前记为已用，工具报错不得补点。仅悬停可展开但无法操作则停手。'
    '只获焦不算展开。菜单打开保持活动，先不回弹窗。只按展开后的新截图点击同一菜单中唯一可见、'
    '可用、无遮挡且完整匹配的目标文字中心一次，禁止按行号推算。动画或加载中按状态变化复核，禁止空转。'
    '菜单消失、验证页、用户干预或失焦立即停手。确认未选择时，校准失败选 visual_uncalibrated，'
    '目标不唯一选 visual_ambiguous，稳定且明确未展开选 visual_menu_unopened，点「未选择，记录阻塞」一次。'
    '前两种报 sort_native_unavailable，后者报 sort_native_menu_unopened。'
    '选择后看新图核对实际值，再回原弹窗核实 attempt。两次视觉点击记 visual_both。'
    '动作和观察分开，依次输出单行阶段标记 SHEIN_SORT:screenshot、SHEIN_SORT:located、'
    'SHEIN_SORT:expand_sent、SHEIN_SORT:select_sent、SHEIN_SORT:verified、SHEIN_SORT:begin_sent、'
    'SHEIN_SORT:first_batch、SHEIN_SORT:terminal。只输出实际发生的阶段，未观察到的保留 unknown。'
)


def instructions() -> str:
    if os.environ.get('SHEIN_VISUAL_NATIVE_SORT') != '1':
        return ('SHEIN 视觉鼠标开关关闭，暂停新排序，禁止开始、展开、选择或启动采集。'
                '只读复核已有回执，保留未决操作。无在途写入时以 search 阶段 page_unreadable、'
                'symptom=sort_native_unavailable 报告暂停。')
    calibration = Path(__file__).resolve().parent / 'tests/fixtures/shein_native_hit_test.html'
    targeting = (
        '使用前核实已校准的原图恒等映射。若本会话尚未校准，仅在绑定前使用同一窗口独立标签，'
        f'粘贴并核对本地地址 {calibration.as_uri()} 后打开，禁止向搜索引擎提交路径。'
        '仅在离线底板内用三个非共线点校准，另两个点每轴误差不得超过2原图像素。'
        '点击中心距边界至少4原图像素。关闭测试标签，重核原窗口及标签。'
        '窗口、显示器、缩放或尺寸变化即作废。无法确认则停止，禁止在业务页校准，禁止保存或上传定位图、坐标或控件树。'
    )
    extension = Path(__file__).resolve().with_name('shein_extension')
    return (
        '以 search_next 或 search_term_save 最新有效回执为准。仅在 protocol=homepage-continuous-v1、stage=search 且带 sort_code 时按以下流程操作。非终止分片先对账和续传，不得重新触发采集。仅已暂停、已导出前缀全部确认且无在途分片时，按最新 search_next 的批号和锚点从断点续采。终止回执直接给出新排序或新词时按新步骤核验。'
        '以当前回执指定的词、排序和起始批次为准。每词只采第 1 页，先 Most Popular，再 Top Rated。'
        '禁止采 Recommend，已完成的排序不重采。'
        '根据已核实的扩展信息和当前工具栏核对已启用的「SHEIN 运营中心绑定版采集器」，'
        f'加载目录为 {extension}（~ 表示用户主目录），版本至少 0.7.0。'
        '本次会话记住核实的扩展 ID，只选对应的「SHEIN 运营中心绑定版」，'
        '不选择 Collect SHEIN evidence。身份不唯一或版本无法核实则报告 extension_identity_unverified。'
        '确证低版本报告 extension_version_unsupported。此时不要打开采集弹窗。'
        '同词续采先核对原任务标签。已触发采集或回执不明先只读查状态，禁止重触发。'
        '在 SHEIN 美国站核对搜索标题与 query 和第 1 页。词或页错误时用原词重新定位最多一次。'
        '通过 cua.getApp("Google Chrome") 读取当前普通窗口的原生控件树，核对标签和地址栏。'
        f'{targeting}禁止估点、按屏幕倍数猜坐标、盲按方向键、拼排序 URL 或重复刷新。'
        '在同一结果标签保留路径与查询参数，只替换为最新步骤的完整 fragment。'
        '打开已核实的扩展，检查后台及当前页均显示 native-sort-v3、homepage-continuous-v1、controls-v1、visual-native-v1、term_id、offset 和目标 sort_label。'
        '普通 collector.html 只读就绪提示不代表任务就绪。不点连接或 Begin collection。'
        '若站内导航丢标记且原窗口、标签、词、首页都可核实，仅重新附加原标记最多一次。'
        '不符报 term_marker_mismatch，标记正确但缺控件报 homepage_controls_missing。'
        '旧脚本先对账再提示重载，不能让旧面板采集。先核实已保存批数，已导出只对账。'
        '开始授权前调用 binding_status({})，核对 accepted=true 和 binding.sort_context 的 term_id、'
        'query_index、sort_code、offset（等于 batch_index 和 fragment 的起始批次）、lease_epoch。'
        '任一缺失、请求失效、租约换代、预算耗尽或任务取消，立即停止。仅能确认原绑定和同一 attempt 时，'
        '对未启动操作尽力执行「撤销本轮排序」cancelNative。禁止传递租约令牌。排序计入总预算。'
        '仅 ready 且无未决动作时，由 Codex 点击「开始原生排序」最多一次。扩展只读监听，禁止扩展模拟点击。'
        '原已选中时自动验证，零点击。arming、verifying 只等状态，禁止操作页面。'
        '仅在本次直接返回「本次原生操作已授权」grant=true、native_active、owner=native、新 attempt、'
        '目标、term、offset、窗口和标签均一致且未采集时关闭弹窗，重读原页 Sort By。'
        '重开弹窗不恢复许可。排序没有独立截止，仍遵守任务预算、租约和单次工具保护。'
        f'{_VISUAL_HANDOFF}'
        '结果不明或 unknown 只读复核，不得重选。已选中且仍为 native_active 时可核实 attempt 后点「仅复核排序」一次。'
        'pending 等待刷新证据。仅同一 attempt 的 verified，原词、首页、目标值、刷新与任务均有效，'
        '由 Codex 自动点击「开始已核验首页采集」beginVerified 一次，不需用户确认。'
        '操作结果不明报 sort_action_unconfirmed，值不符报 sort_unconfirmed，列表未刷新报 sort_refresh_unconfirmed。'
        'blocked 或无法核实时停止。collecting 不再启动，保持标签不变，等待连续滚动并按序提交全部分片。'
        '首页采集期间不做商品视觉评分、不翻页。保留 diagnostic，只有页尾或明确无结果才能结束该页。'
        '按 search_term_pending 和 search_term_save 协议对账，仅补缺失批次。'
        '只有对应 term_id 的终止回执与最终批次数一致才确认扩展缓存。'
        '两页完成后按回执继续，禁止提前入库。paused 时停止。'
        '上述首页故障仅在确认无未决写入时报告，示例 '
        '{"operation":"page_blocked","data":{"code":"page_unreadable","diagnostic":{"stage":"search",'
        '"symptom":"sort_unconfirmed","page_type":"search","tab_match":"yes"}}}。'
        '替换为已核实的 symptom、实际 page_type (search 或 extension) 与 tab_match (yes/no/unknown)。'
        '只有 accepted=true 才算已登记暂停。登录、验证码、失联和用户干预沿用专用流程。'
    )

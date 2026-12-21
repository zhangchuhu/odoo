"""Native SHEIN search instructions shared by both candidate selection modes."""
import os
from pathlib import Path


_CONTROL_HANDOFF = (
    '已达目标零点击，已展开不点触发器。否则优先使用工具明确支持的原生悬停一次。'
    '工具若提供同一已核实标签的原生 move，使用该标签新读取的控件编号，禁止跨窗口复用。仅当前控件边界、窗口、坐标空间均已核实时才可按边界移动指针至内部，否则记录 hover_unavailable。'
    '保持指针，约 300 毫秒后复读，最多观察 2 秒，结束前再读一次。'
    '未悬停且确认关闭并声明可展开时执行一次原生展开，再读菜单。输入框获得焦点不能证明展开。'
    '控件不可用报 sort_native_unavailable，仍未展开报 sort_native_menu_unopened。'
    '菜单打开保持活动，先不返回弹窗。仅选唯一可见可用且与目标完全一致的菜单项一次。'
    '菜单消失、标签变化或出现验证立即停止。先在原页面核对当前值，再回同一弹窗。'
    '在本次任务说明按实际工具反馈记录hover_opened、hover_no_menu、hover_unavailable、expand_opened 或 menu_lost，缺证据保留 unknown。'
)

_VISUAL_HANDOFF = (
    '已达目标零点击，已展开不点触发器。只允许在弹窗明确显示「本次原生操作已授权」的新 native_active 中操作，'
    '读到历史 reserved、unknown 或工具回包不明只能复核。按弹窗 remaining_ms 扣除已耗时间，'
    '原始 90 秒、任务预算及租约取最早截止，无法核实剩余时间时停手。过期仅刷新状态。'
    '每一步优先用明确可操作的原生控件。仅工具确实提供同标签原生悬停时可悬停一次，否则记 hover_unavailable。'
    '仅当原生控件缺少唯一可执行动作、已确认视觉能力与坐标系时，才用当前 Chrome 应用的 getAXStateAndScreenshot '
    '获取控件树和新截图，用窗口原图坐标 click([x,y])。仅限排序箭头和目标选项。'
    '每次核对原窗口、标签、词、首页、焦点、缩放、截图尺寸、滚动位置、菜单归属、遮挡和剩余时间。'
    '页面变化立即废弃旧坐标，菜单消失、证据冲突、验证页或窗口切换立即停止。'
    '控件和视觉共享一次展开、一次选择，发出前记为已用，工具报错也不得补点。'
    '未悬停且确认关闭时才展开，视觉定位 Sort By 当前值右侧下拉箭头热区内部，避开输入框、边框及其他筛选器。'
    '每次操作后立即 getAXState，约 300 毫秒复读、最多观察 2 秒。输入框聚焦不算展开。'
    '菜单打开保持活动，先不回弹窗。核实唯一可见可用且精确匹配的目标项，若需视觉定位，用展开后的新截图点击目标文字中心，禁止按行号推算。'
    '选择后核实页面当前值，再回原弹窗核实 attempt。仅箭头用视觉记 visual_arrow，仅选项用视觉记 visual_option，两者记 visual_both。'
    '纯控件按实际情况记 expand_opened、hover_opened、hover_no_menu、hover_unavailable 或 menu_lost。'
    '仅明确未发出选择且原绑定仍有效时，无法校准记 visual_uncalibrated、目标不唯一记 visual_ambiguous、'
    '菜单未展开记 visual_menu_unopened，选择原因并点「未选择，记录阻塞」一次。前两者报 sort_native_unavailable，后者报 sort_native_menu_unopened。'
    '若动作不明、失败报告被拒或可能已选中，保留 unknown，仅走复核。'
)


def instructions() -> str:
    visual = os.environ.get('SHEIN_VISUAL_NATIVE_SORT') == '1'
    calibration = Path(__file__).resolve().parent / 'tests/fixtures/shein_native_hit_test.html'
    targeting = (
        '视觉接管仅限 0.6.0 及以上的 SHEIN 美国站首页 popular/rated，要求任务弹窗后台和当前页均显示 controls-v1 和 visual-native-v1。'
        '缺少任一能力只用原生控件。只放行已实测的 macOS Chrome 2× 默认缩放，须核实窗口原图到点击为恒等映射。新会话若无工具明示的原图同坐标契约，'
        f'仅在排序开始前且尚无活动绑定时，在同窗口独立标签打开离线校准页 {calibration.as_uri()}。'
        '仅在安全底板内取三个非共线点验证恒等映射，另两个点每轴误差不得超过2原图像素。'
        '点击中心距边界至少4原图像素。校准后关闭测试标签，重核原窗口及标签。'
        '窗口、显示器、缩放、尺寸变化即作废。非恒等、环境未核实或校准不可行则仅用控件。禁止在业务页校准，禁止保存或上传定位图、坐标或控件树。'
        if visual else '禁止截图判位。'
    )
    extension = Path(__file__).resolve().with_name('shein_extension')
    return (
        '以 search_next 或 search_term_save 最新有效回执为准。仅在 protocol=homepage-continuous-v1、stage=search 且带 sort_code 时按以下流程操作。非终止分片先对账和续传，不得重新触发采集。仅已暂停、已导出前缀全部确认且无在途分片时，按最新 search_next 的批号和锚点从断点续采。终止回执直接给出新排序或新词时按新步骤核验。'
        '以当前回执指定的词、排序和起始批次为准。每词只采第 1 页，先 Most Popular，再 Top Rated。'
        '禁止采 Recommend，已完成的排序不重采。'
        '在 Chrome 扩展管理界面核对已启用的「SHEIN 运营中心绑定版采集器」，'
        f'加载目录为 {extension}（~ 表示用户主目录），版本至少 0.6.0。'
        '本次会话记住核实的扩展 ID，只选对应的「SHEIN 运营中心绑定版」，'
        '不选择 Collect SHEIN evidence。身份不唯一或版本无法核实则报告 extension_identity_unverified。'
        '确证低版本报告 extension_version_unsupported。此时不要打开采集弹窗。'
        '同词续采先核对原任务标签。已触发采集或回执不明先只读查状态，禁止重触发。'
        '在 SHEIN 美国站核对搜索标题与 query 和第 1 页。词或页错误时用原词重新定位最多一次。'
        '通过 cua.getApp("Google Chrome") 读取当前普通窗口的原生控件树，核对标签和地址栏。'
        f'{targeting}禁止估点、按屏幕倍数猜坐标、盲按方向键、拼排序 URL 或重复刷新。每次变化重新获取控件。'
        '在同一结果标签保留路径与查询参数，只替换为最新步骤的完整 fragment。'
        '打开已核实的扩展，检查后台及当前页均显示 native-sort-v2、homepage-continuous-v1、controls-v1、term_id、offset 和目标 sort_label。'
        '普通 collector.html 只读就绪提示不代表任务就绪。不点连接或 Begin collection。'
        '若站内导航丢标记且原窗口、标签、词、首页都可核实，仅重新附加原标记最多一次。'
        '不符报 term_marker_mismatch，标记正确但缺控件报 homepage_controls_missing。'
        '旧脚本先对账再提示重载，不能让旧面板采集。先核实已保存批数，已导出只对账。'
        '仅 ready 且无未决动作时，由 Codex 点击「开始原生排序」最多一次。扩展只读监听，禁止扩展模拟点击。'
        '准备最多 5 秒。原已选中时自动验证，零点击。arming、verifying 只等状态，禁止操作页面。'
        '仅在本次直接返回「本次原生操作已授权」grant=true、native_active、owner=native、新 attempt、'
        '目标、term、offset、窗口和标签均一致且未采集时关闭弹窗，重读原页 Sort By。'
        '重开弹窗不恢复许可。原生操作 90 秒内且不得超过 remaining_ms、任务预算、工具调用和租约中最早截止。'
        '全程串行。悬停、控件展开或视觉箭头点击三选一，共一次展开机会。选择最多一次，工具报错不得补点。'
        f'{_VISUAL_HANDOFF if visual else _CONTROL_HANDOFF}'
        '点击后结果不明或 unknown 只读复核，不得重选。已选中但仍为 native_active 才可核实 attempt 后点「仅复核排序」一次，不操作网页。明确未选择且确认未展开时按控件或视觉方式选 menu_unopened 或 visual_menu_unopened，点击「未选择，记录阻塞」。'
        '仅扩展 CHECK 核实排序、原词、第 1 页和列表刷新稳定后自动采集，刷新等待最多 20 秒。'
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

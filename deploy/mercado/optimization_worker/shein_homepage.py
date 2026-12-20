"""Native SHEIN search instructions shared by both candidate selection modes."""
from pathlib import Path


def instructions() -> str:
    extension = Path(__file__).resolve().with_name('shein_extension')
    return (
        '仅对 search_next 返回的 stage=search 且带 sort_code 的步骤执行以下流程。'
        '每词只采第 1 页，先 Most Popular，再 Top Rated。禁止采 Recommend。'
        '在 Chrome 扩展管理界面核对已启用的「SHEIN 运营中心绑定版采集器」，'
        f'加载目录为 {extension}（~ 表示用户主目录），版本至少 0.5.0。'
        '本次会话记住核实的扩展 ID，只选对应的「SHEIN 运营中心绑定版」，'
        '不选择 Collect SHEIN evidence。身份不唯一或版本无法核实则暂停，不猜测。'
        '此时不要打开采集弹窗。按本轮 query 在 SHEIN 美国站真实搜索，核对结果标题和第 1 页。'
        '在可见 Sort By 菜单选择 sort_label 并确认排序生效。'
        '在同一结果标签保留路径和查询参数，只替换为当前步骤返回的完整 fragment，不拼接或复用旧值。'
        '然后打开已核实的扩展，核对 homepage-continuous-v1 与「采集当前首页」。'
        '普通 collector.html 面板表示未进入任务上下文，不能用来判断版本。'
        '不点普通连接或 Begin collection 按钮。仅确证版本过低或后台协议明确不兼容才提示更新或重载。'
        '确认本轮未开始才点击「采集当前首页」一次，保持标签不变，等待连续滚动并按序提交全部分片。'
        '首页采集期间不做视觉、不翻页。保留 diagnostic，只有页尾或明确无结果才能结束该页。'
        '两页完成后按回执继续，禁止提前入库。paused 时停止。'
    )

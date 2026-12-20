"""Native Chrome entry shared by the read-only probe and card-only tasks."""

CHROME_APP_CALL: str = 'let app = await cua.getApp("Google Chrome");'
CHROME_ACTION_TIMEOUT_MS: int = 90000


def native_chrome_instructions(*, search_ready=False) -> str:
    entry = ('宿主已核实当前请求 binding_status，gallery_step=null，next_operation=search_next。'
             '直接执行一次 search_next，不重复首查。' if search_ready else '先读取 binding_status，')
    return (
        f'{entry}纯回执操作无需打开网页。首次需要浏览器时，'
        f'单独调用 `{CHROME_APP_CALL}`，任务中每次 CUA 调用设置 timeout_ms={CHROME_ACTION_TIMEOUT_MS}。'
        '核对 Chrome 普通原生窗口、任务标签和扩展。本次执行复用已核实的窗口，勿操作无痕或无关页面。'
        'CLI 重启后重新获取原生窗口，不跨进程复用句柄。'
        'getBrowser、createBrowserTab 或全局枚举失败时，继续使用已核实的原生窗口，不能据此上报浏览器失联。'
        '工具重置或原生调用超时后先重新获取窗口，只读复核一次，通过页面、弹窗、下载及桥接回执确认上一步是否生效。'
        '已触发或结果未知时不得重复点击、导出或提交。仅原生复核仍无法操作 Chrome 时才报告 browser_unavailable。'
        '遇权限限制、政策拒绝或用户中断立即停止，不得绕过。'
    )

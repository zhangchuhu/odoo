# SHEIN 原生排序诊断

在隔离 Chrome 使用本地测试页。核对标题、词和首页后直接排序，核实当前值和刷新后设置标记，再打开扩展并显式启动。优先使用实时控件树定位，缺少定位信息才以清晰新图辅助。已选中不点，菜单已开跳过触发器。仅点击成功且明确只获焦时，允许在同一 Sort By 选择控件（非文本输入框）按一次空格。选择最多一次。动作不明时只读复核。

在 Worker 的 invocation_telemetry 中按 request_id、checkpoint 和 id 顺序查看以下事件。按 search_epoch 和 round 关联领取轮次、词和排序。

| 来源 | 记录 | 含义 |
| --- | --- | --- |
| browser_start / browser_end | getAXState、getScreenshot、click、pressKey | 原生工具调用、状态和耗时 |
| agent_shein_sort | receiver_missing、receiver_retry | 首次发现缺少页面接收端、核对后刷新并准备重试 |
| agent_shein_sort | ax_target、image_target | 原生控件或截图定位 |
| sort_keyboard | expand 加 returned、failed、unknown | 空格展开的工具回执 |
| sort_capture | image_decoded、image_invalid、no_image、tool_failed、result_unknown、image_too_large、event_oversize、event_incomplete | Worker 能否从工具回执解码图片 |
| agent_shein_sort | model_visible、model_missing、model_unreadable | 模型报告本次看到清晰图片、没看到图片或图像不可读 |
| agent_shein_sort | button_found、button_missing、button_ambiguous | 排序控件是否唯一可定位 |
| sort_mouse | expand 或 select 加 returned、failed、unknown | 对应原生点击的工具回执 |
| agent_shein_sort | menu_open、menu_closed、menu_unknown | 控件树或新图核实展开结果 |
| agent_shein_sort | option_found、option_missing、option_ambiguous | 选项定位 |
| agent_shein_sort | already_selected、verified、verify_pending、verify_mismatch、verify_stale、verify_unknown | 模型报告初始状态或扩展复核结果 |

接收分片后，bridge 的 search_term_save:sort_proof_popular_changed:ok 等记录标识已接收的排序与刷新证据。缺少标记表示未知。图片回执可能被 CLI 裁剪，模型自报也无法独立证明图像传输。结合相邻的 native-sort-v5 回执和首批 search_term_save 核对。诊断无法推进采集或替代授权。

sort_page_ready、sort_value_checked、marker_checked、popup_ready、begin_sent、first_batch、terminal、receipt_confirmed、cache_acknowledged 分别记录执行阶段。原生控件已定位时截图为未使用。模型报告须与工具和桥的实际回执分开核对。

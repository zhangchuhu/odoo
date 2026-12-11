# SHEIN 连续搜索转图库修复计划

**目标**　让连续搜索在首词达标后正常提交候选并进入图库，让 #505 从已提交的 13 件候选继续逐件入库。

**基线**　诊断提交 335aab9a3。真实任务 #505、采集单 #327、快照 #352。故障副本中进度为 (0, 23, 15, 9, 46)，五个值依次为完整搜索页数、详情数、持久图片数、搜索扩展标记、持久步骤数。任务有 7 批卡片，30 件销量明确，15 次视觉判断，13 件合格。视觉次数与持久图片数在本例均为 15，两者含义不同。结束原因为 visual_limit_reached。设计依据见同目录 2026-12-03-shein-continuous-search.md。

以下路径以 deploy/mercado/optimization_worker 为根，使用现有 Python、SQLite、Odoo 和 macOS Worker。

## 1. 固定失败样本

- [ ] 在 tests/test_interactive_dispatcher.py 保留旧策略拒绝上述元组的诊断测试。新增连续搜索案例，模拟从 prepared 经 submit_staged 进入 candidate_images_pending，由子进程正常退出。复现当前末次进度核对抛异常、invocations 留在 unknown 的行为。
- [ ] 在 tests/test_research_service.py 用隔离账本构造一轮连续搜索样本。使用同一 request_id、plan_digest、lease_epoch，通过实际进度读取路径核对部分结束的搜索轮、队列、详情和证据。用 #505 的只读副本复核数字，保留预期值，测试套件不依赖生产数据库。

## 2. 按任务模式验证进度

- [ ] 修改 research_service.py 的 receipt_progress 和 interactive_dispatcher.py 的 _verified_progress。由 Worker 根据不可变快照的 search_mode、已绑定的 SHEIN 策略以及当前作用域的分轮账本决定是否使用连续搜索语义。使用单独的内部类型或显式模式参数传递这一事实。已有历史适配器继续接受原元组。
- [ ] 对连续模式，从同一只读事务取得批次、队列、详情、视觉证据等所需计数。沿用现有入账校验，确认详情属于本队列、视觉证据属于已处理商品。搜索词部分完成且已有有效批次时允许进入详情。首词达到 30 只是常见路径，合法的部分完成场景也要支持。
- [ ] 保持完整搜索页数的真实值。允许完整页为 0 时存在详情。跨词、缺批、待补清单沿用原有对账逻辑；临时详情进展不能作为发布最终候选的凭据。零批且无候选允许按既有结束策略收口。
- [ ] 首次调度和子进程返回后的末次检查使用同一套语义。保留计数类型、范围、已确认进度单调性检查。计算 checkpoint 时保留原有字段及顺序，避免仅因改版生成第二份执行记录。持续记录分支、失败条件、阶段和计数。
- [ ] 覆盖首词达标、首词部分结束、多词去重、零候选、达到视觉上限、跨任务或租约证据、错误详情归属、未完成交接。Mercado 以及非连续模式原有保护分别做正反测试。

## 3. 验证图库交接和重复恢复

- [ ] 在 tests/test_research_service.py 和 tests/test_gallery_recovery.py 覆盖“候选已提交、首件 manifest 尚未取得、上一轮 invocation 为 unknown”。复用 research_service.py 的 continue_scoped_startup，同一服务独占锁内核对任务、快照、当前所有权、候选证据摘要和平台回执。
- [ ] 使用已有 gallery_advanced、next_gallery_step 和已登记的候选清单确定下一步。对 Odoo 已接受的候选提交复用回执；只有具备可重放证据的 invocation 才允许解除 unknown。任何上传结果未知时先查询对应回执再决定是否重发。保留真正未知操作的等待状态。
- [ ] 测试首次恢复、连续恢复两次、首件已入库后重启和上传应答丢失。断言不重跑搜索、视觉或候选提交，不重复创建附件和图库记录，并能处理下一个商品。
- [ ] 在 deploy/mercado 运行 ../../.venv/bin/python -m unittest optimization_worker.tests.test_interactive_dispatcher optimization_worker.tests.test_research_service optimization_worker.tests.test_gallery_recovery optimization_worker.tests.test_direct_gallery optimization_worker.tests.test_cooperative_research_host。再用 #505 的隔离账本运行实际调度检查，验证下一步为首件 manifest，旧策略回归仍能识别异常。

## 4. 发布并恢复原任务

- [ ] 记录当前版本，重新读取 #505 的远端状态、租约、本地请求、候选摘要、已确认清单、入库和上传回执。若等待期间已有进展，以最新回执确定起点。
- [ ] 部署同一个 Worker 版本，确认无正在写入的其他执行后重载本机 research-host。通过正式启动恢复入口继续 #505。租约过期时使用已有的所有权恢复流程；恢复后以当前租约重新验证既有数据。此修改不涉及浏览器扩展或 Odoo 数据库迁移。
- [ ] 第一项现场验收要求 Worker 成功进入图库调度，产生首件有效 manifest。第二项要求一件实际处理成功的商品在 Odoo 有唯一图库记录，且图片顺序及内容摘要可回读。分别记录任务、商品、回执及时间。
- [ ] 跟踪全部 13 件候选。逐件核对成功入库或按已有重试策略跳过的原因。仅当全部候选都有终态、待确认上传为零且 Odoo 与 Worker 数量一致，才报告完成。若所有商品均因外部原因跳过，应单列“真实入库未验证”。
- [ ] 若发生跨任务写入、重复入库或摘要冲突，暂停该执行，保全账本和回执，回退本次 Worker 提交。通过正常对账接口处理已提交的结果，避免重复发送平台操作。


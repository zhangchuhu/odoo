# SHEIN 首页连续采集实施方案

恢复 #871 在原窗口活动标签上的连续采集行为。以 6dba8667b 为基线，发布 0.10.4，保持 marker-sort-v1、权限、存储格式和回执协议。以下路径以 deploy/mercado/optimization_worker 为基准。

## 1. 复现与验收

- [x] 用 Node 的 sort_fixture 模拟弹窗获得焦点、切到另一窗口再返回、持续失焦和中途查看进度。每轮只启动一次，读取进度不关闭弹窗，导出一份完整终包。
- [x] 反向用例覆盖同窗口切标签、跳转中、URL 改变、窗口迁移和文档更换。发生变化的帧不得写入。
- [x] 先运行 node --test tests/shein_{auto_attach,auto_capture,marker_popup}.test.cjs 确认旧版失败，修改后复跑。
- [x] 在 tests/acceptance/shein_marker_rounds.py 中让一组 Chromium 用例持续返回 focused=false。两种排序均须取得 running 回应、终包和确认。

## 2. 实现与回归

- [x] sort_session.js 复用 checkTab 核验原窗口、唯一活动标签、完整 URL 和待导航状态。inspect 校验普通非隐身窗口、文档和排序。
- [x] term_background.js 移除跨窗口失焦锁和等待。保留原窗口切签、导航事件计数、截图前后复查和提交前校验。popup_entry.js 等待启动回应，允许随时查进度。
- [x] 同步 manifest、shein_homepage.py 和 RESEARCH_BRIDGE.md。原生搜索和排序仍要求操作目标正确。保持先核对再设标记、显式启动和逐批回执。
- [x] 在仓库根目录设置 PYTHONPATH 指向 deploy/mercado，SHEIN_FIXTURE_PY 指向虚拟环境解释器。执行 node --test deploy/mercado/optimization_worker/tests/*.test.cjs。在 Worker 目录执行 python -m unittest discover -s tests 和 PYTHONPATH="tests:$PYTHONPATH" python tests/acceptance/shein_marker_rounds.py。

## 3. 发布与原任务核验

- [ ] git diff --check 后提交。确认正式 19.0 干净且 Worker 空闲，备份版本、服务配置和进程信息。暂停研究 Worker，git merge --ff-only codex/shein-continuous-871，校验清单仅版本变化。启动服务并核对进程、锁和心跳。仅重载对应的 Chrome 扩展并核实 0.10.4。
- [ ] 核对任务 #961、快照 #527、等待状态、上一轮租约已结束和已确认批次。仅在确认旧标记属于该任务且无未处理下载时清理旧标记并刷新。通过 Odoo 原任务恢复入口继续，禁止创建替代任务。
- [ ] 按顺序核对 Most Popular 已确认的 16 批、Top Rated 从 7 批续传、终包、Worker 接收、候选筛选和目标 5 件的实际入库。记录最后成功步骤与阻断原因。

## 4. 风险与回退

跨窗口切换和原窗口切签分别测试。保留断点商品行的身份核对，遇到锚点不符、验证页或未知回执时保留原记录，先查明原因。若版本引入回归，等待当前写入结束，暂停研究 Worker，在本地 19.0 上 git revert 本次发布提交，重启 Worker，重载并核对旧扩展版本。全程保留业务数据和确认记录。

## 发布前验证记录

旧版复现 4 项失败。0.10.4 通过 26 项针对性测试、367 项 Node 测试和 1604 项 Python 测试。隔离 Chromium 的 4 组用例完成 8 次采集与回执，无重复批次。该套件用页面截图替代扩展截图并拦截下载。额外调用原生截图时，测试中的程序化开窗没有获得 activeTab 授权。正式环境仍须通过工具栏打开扩展，核验真实截图与 Worker 回执。

# 顶部店铺切换联动与多店铺批量筛选 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal**　在已授权店铺间安全切换，并将一次多店筛选拆成可恢复、独立落库的单店任务。

**Architecture**　顶部复用 `meli_store_selection`。工作台按本机 `shop_id` 查询。新增筛选总任务和子任务，由 Mac 独立进程推进现有 `screening_preview` 和 `screening_execute`。保持一个筛选批次对应一家店。

**Tech Stack**　Odoo 19.0、Owl、PostgreSQL、Python、macOS launchd、Node test、Odoo TransactionCase 与 HttpCase。

**Spec**　[交互与验收基准](../specs/2026-12-17-store-switch-bulk-screening.md)

## Global Constraints

- 所有店铺 ID 使用当前业务库整数主键。禁止以店名、列表顺序、线上授权 ID 或缓存作为授权依据。
- 限当前公司，遵守现有记录规则、优化角色及 BFF 读取权限。发起、调度、落库和查询均复核权限。单店历史调用及授权刷新策略保持兼容。
- 首期 MLM Full 仓。库存按图片变体组汇总，销量按整条链接统计。已有接口支持最多 1000 条搜索窗口，超过上限明确失败，禁止截断或自动缩短时间。检查点最老观测超过 2 小时失效。
- 公司级采集和图库继续共享。禁止将后台任务当前店铺从浏览器上下文推导出来。切店不改变已提交任务归属。
- 仅在开发工作树提交，经验证后将 19.0 快进至部署目录。禁止在部署目录直接改代码。真实试运行限读取或明确选择的本地建批，不进行平台写操作。

## Review Focus

1. A 店详情加载很慢，此时已切到 B 店。旧响应及定时器不得覆盖 B 店。
2. 新店无记录、两店同名、历史批次无新建商品。仍要列出正确店铺和批次。
3. 确认请求超时或双击、Worker 在落库与回执间退出。每店最多生成一个批次。
4. 排队后店铺改绑、人员权限收回或授权过期。不得切换到别店凭据，也不能泄露订单数据。
5. 一店失败、其他店零命中或全部已有。准确区分计数，重试不重复创建已成功记录。

---

## 代码落点与验证环境

路径基准为仓库根目录。下文 A 代表 `deploy/mercado/addons/meli_accounts`，O 代表 `deploy/mercado/addons/meli_optimization`，W 代表 `deploy/mercado/optimization_worker`，T 代表 `deploy/mercado/tests`。每项只暂存该项列出的改动，检查 `git diff --cached --check` 后提交。生产 Odoo 由 `W/odoo_launchd.py` 以 `--max-cron-threads=0` 运行，不能仅新增本机 ir.cron。

在基于最新 19.0 的开发工作树运行以下命令。准备一次性 PostgreSQL 测试库和隔离配置，配置的 addons_path 指向开发工作树，禁止使用业务库或真实平台凭据。脚本中 PY 指向已有 Odoo 虚拟环境，TEST_CONF 必须显式设置。

```bash
export PY=/Users/hugo_1/Workspace/PythonProject/odoo/.venv/bin/python
export PYTHONPATH="$PWD/deploy/mercado"
export TEST_DB=meli_scope_disposable
: "${TEST_CONF:?请设置隔离测试配置的绝对路径}"
"$PY" odoo-bin -c "$TEST_CONF" -d "$TEST_DB" -i meli_optimization,meli_token_sync --stop-after-init --max-cron-threads=0
function run_store_suite() {
  "$PY" odoo-bin -c "$TEST_CONF" -d "$TEST_DB" -u meli_accounts,meli_optimization \
    --test-tags "$1" --stop-after-init --http-interface=127.0.0.1 --http-port=54967 --max-cron-threads=0
}
function run_workbench_suite() {
  node --test deploy/mercado/tests/test_workbench_actions.mjs deploy/mercado/tests/test_workbench_ui.mjs
}
```

新增 Odoo 测试通过 `O/tests/__init__.py` 导入，模型通过 `O/models/__init__.py` 导入。所有平台请求使用固定响应或 mock。验证结果以测试数量大于 0 且无失败、无报错为准。

### Task 1　店铺范围与历史记录

**文件**　新增 `O/models/store_scope.py`、`O/tests/test_store_scope.py`，修改 `O/models/workbench.py`、`O/models/variant_workbench.py`、`O/models/screening_results.py`、`O/models/list_metrics.py` 和对应导入文件。

**接口**　新增 `workbench_store_scope() -> {company_id, stores, can_screen}`，店铺项含 id、name、site、可筛选标志和受限原因。新增 `_wb_store(shop_id, *, screening=False) -> store`。工作台 RPC 上下文增加 `optimization_scope_v2=True` 和 `meli_store_selection`，取整数或 `unassigned`。旧接口的 shop 字符串参数仅保留旧调用兼容。

- [ ] 写 `StoreScopeCase.test_empty_and_same_name`，断言同名两店均可选且空店结果为 0。`test_existing_only_batch` 断言 16 条已有、无新建的筛选批次可见。`test_other_company_and_forged_id` 断言跨公司 ID、布尔值、无权限 ID、混店同步请求均拒绝。
- [ ] 执行 `run_store_suite /meli_optimization:StoreScopeCase`，先看到接口缺失或范围错误。
- [ ] 以当前用户读取当前公司 connected 店铺，复用 `workbench_variant_shops` 的权限逻辑。可看历史与可新建筛选分开判定。未绑定、身份异常、暂无可用凭据必须给出明确原因；暂停同步且凭据仍可用时提示到期时间。不得返回 Token。
- [ ] 在 `workbench_overview` 查询前限制 company_id、collection=False、shop_id。普通批次按当前店 case 归属，筛选批次按 screening.shop_id 归属，取并集去重，零命中批次仍可见。统计卡、任务数、分页与列表使用同一店铺范围；批次和商品详情按 ID 再校验。公司级独立采集单独查询。顶栏的待归属仅选普通空 shop_id 记录。
- [ ] 对 `_wb_case`、变体预览与新建、批次结果、价格和销量同步、效果观察及发布预览和确认做入口清单检查。工作台范围与持久化归属冲突时拒绝；缺少界面上下文的后台服务仍按原权限和持久化记录校验。禁止拿顶栏替换发布目标。对历史无归属商品关闭店铺相关写入。
- [ ] 增加只读 `_audit_unassigned_cases() -> list[dict]`，限定普通记录。检查全部有效快照的公司、数值店铺 ID、站点、卖家是否唯一一致。列出可核实与冲突清单，不自动改写历史快照或推断变体身份。单独复核后才允许修复关联。用 `test_legacy_unassigned` 断言手工样本保持待归属。
- [ ] 重跑前述测试和 `run_store_suite /meli_optimization:ScreeningCase`，通过后提交 `Scope optimization reads and actions to the selected local store`。

### Task 2　顶部切换与工作台联动

**文件**　修改 `A/static/src/store_switcher.js`、`A/static/src/store_switcher.xml`、`O/static/src/workbench.js`、`O/static/src/workbench_helpers.js`、`O/static/src/workbench.xml`、`T/test_workbench_actions.mjs`、`T/test_workbench_ui.mjs`、`O/tests/test_workbench_browser.py`。

**接口**　在已有服务增加 `registerWorkbenchSwitch(handler) -> unregister`。handler 接收 `(nextId, commitSelection) -> Promise<boolean>`。commitSelection 只在切换被接受时更新响应式状态、user context 和本地偏好。Owl 组件挂载注册、卸载注销。

- [ ] 写 `switch_drops_late_response`、`dirty_form_cancels_switch`、`same_user_two_companies`、`non_workbench_keeps_products_redirect`。断言延迟返回、未保存表单、公司变化和普通商品页均符合规格。运行 `run_workbench_suite` 确认失败。
- [ ] 服务只加载当前公司可读 connected 店铺，显示“#本机编号 · 名称”。首次读取旧偏好前验证，存储键追加公司 ID。无工作台处理器时保留原商品页面跳转。无有效旧选择时在工作台显示选择提示，不隐式选中另一店或全店。
- [ ] 工作台启动先取店铺范围，再恢复按库、用户、公司、店铺隔离的会话位置。切换时递增 navigationVersion 和 loadGeneration，终止轮询、清除详情、预览、批次、页码、查询和旧店缓存；在新店响应到达前清空旧行。为每个异步回调核验当前范围和请求代次。已有写入提交期间禁切换，未保存草稿给用户返回编辑的机会。
- [ ] 去掉普通列表中按店名二次筛选的下拉框，改显示当前范围。新建优化默认使用当前店，提交时复核 shop_id。批次详情保留原结果与本批新建记录两个入口。公司级页面保留位置并显示“公司共享”。切换只影响本标签页正在进行的工作。
- [ ] 在 HttpCase 中从 A 详情切 B 后刷新，断言无 A 详情、无旧发布按钮、未跳到商品模块。运行 `run_workbench_suite` 和 `run_store_suite optimization_browser`，通过后提交 `Keep the optimization workbench open on store switch`。

#### Task 2 补充验收　四店共享爆款图库

- [ ] 在 O/tests/test_store_scope.py 增加 test_four_stores_share_reference_gallery。以同一公司创建四家店，在第一家入库一条参考图；四次切换调用 workbench_library，断言相同查询返回相同 library_id、图片顺序和总数。另建公司验证不可用，归档后四店都不能新选。
- [ ] 核对 O/models/library.py 的 workbench_library、workbench_library_generate 及 _clone_library_targets。列表明确限定当前公司，不叠加顶部 shop_id 或由切店自动注入的站点过滤。生成时仅校验参考素材同公司、可读、未归档，目标商品另按当前店铺校验，保留已有图片完整性、快照和权限校验。
- [ ] 在 O/tests/test_workbench_browser.py 用 #1584 来源的参考图为 #1585 商品选图，核对目标原图和任务属于 #1585，源图库未复制或改写。切店时独立图库保留检索页，商品详情关闭旧目标选图弹窗。重跑 StoreScopeCase 和 optimization_browser，确认均通过。

### Task 3　多店预览、确认和任务持久化

**文件**　新增 `O/models/screening_run.py`、`O/domain/screening_run.py`、`O/tests/test_screening_run.py`；修改 `O/models/screening.py`、`O/security/security.xml`、`O/security/ir.model.access.csv`、`O/__manifest__.py` 和对应导入文件。

**接口**　挂在现有 `meli.optimization.case` 以供 ORM 调用。以下为新增接口。

| 方法 | 输入与返回 |
|---|---|
| workbench_screen_run_preview(shop_ids, request_key, filters) | 返回 run_id、digest、criteria、逐店名称、编号、seller_id、preview_id、semantics |
| workbench_screen_run_confirm(run_id, digest) | 将已展示的预览一次性置为 queued，重复确认返回已有任务 |
| workbench_screen_runs(page=0) | 当前用户在当前公司发起的任务，倒序 20 条，按可访问子任务汇总 |
| workbench_screen_run_status(run_id) | 返回汇总和可见子任务，含状态、读取次数、最后进度、错误码、批次 ID 与独立计数 |
| workbench_screen_run_retry(run_id, line_id) | 复核冻结身份，只允许重试失败子任务，沿用 preview_id 与 digest |
| workbench_screen_run_cancel(run_id) | 标记未完成子任务停止，保留所有已提交结果 |

- [ ] 写 `ScreeningRunCase.test_preview_only`，断言四店得到四个 preview、0 次商品和订单请求、0 个批次。`test_freeze_and_double_confirm` 断言跨午夜重复提交仍是一个 run，修改条件重用键被拒。`test_revoke_and_change_seller` 断言撤权、换绑及伪造 line_id 无法执行。执行 `run_store_suite /meli_optimization:ScreeningRunCase` 观察失败。
- [ ] 创建受保护模型 `meli.optimization.screening.run`，存 company_id、requested_by、request_key、input_digest、criteria、digest、state、confirmed_at、cancel_requested_at。唯一约束 (company_id,requested_by,request_key)。子表 `meli.optimization.screening.run.line` 存 run_id、company_id、shop_id、主卖家、站点卖家、site、logistic_type、screening_id、state、attempts、next_retry_at、lease_id、lease_until、last_progress_at、completed_reads、error_code 和 stage。唯一约束 (run_id,shop_id) 与 screening_id。批次和计数引用 screening，避免两份事实。沿用 protected、_internal_only、_append、_set，限制普通用户直接写模型，规则限定当前公司和发起人。
- [ ] 界面传 filters 字段 stock_op、stock_value、sales_op、sales_value、window、require_all_skus_in_stock。库存支持 gt、gte，销量支持 lt、lte、off；window 为 rolling_168h 或 previous_7_days。只接受非负整数，拒绝 lt 0。sales_op=off 时省略时间和销量四字段。由服务端捕获一次 now，按 America/Mexico_City 计算带偏移的 [start,end)，调用现有 parse_criteria。测试销量 2/3、库存 15/16、缺失库存、断码、订单边界和仅库存时 0 次订单调用。
- [ ] 先核验当前公司、发起人 editor、BFF reader 与逐店读取授权。对去重排序后的非空 shop_ids 及原始 filters 算 input_digest。按公司、发起人、request_key 取事务锁，重放先查已有 run，再算相对时间。每店用 `multi.<run_id>.<shop_id>` 调用 screening_preview，保存已核实身份。总摘要覆盖发起人、公司、范围、冻结条件和每店预览摘要。任一店在预览时不可用则列明原因，让用户移除后重试，不能悄悄减店。
- [ ] 多店预览禁止绕过确认直接调用原 screening_execute。提取 `_screening_execute_step(preview_id,digest)`，公开单店入口仅接受未关联 run 的预览。历史接口过滤未确认的组内预览。确认时锁父行核对摘要及权限，重复请求返回同一任务。确认后发生的单店异常按子任务隔离。用户改变条件重新预览并换键。
- [ ] 状态接口不得输出 checkpoint、平台响应、Token；仅返回安全字段。父状态从子状态计算，所有成功为 succeeded，成功与失败并存为 partial，全部失败为 failed，有执行中或待重试为 running；取消中为 cancelling，终止后为 cancelled 并保留成功计数。没有成功结果时禁止显示“零命中”。
- [ ] 重跑该类与原 ScreeningCase，确认重复预览和重放均不新增记录，提交 `Persist confirmed multi-store screening runs and immutable child previews`。

### Task 4　后台推进与故障隔离

**文件**　新增 `O/models/screening_dispatch.py`、`W/screening_worker.py`、`W/screening_launchd.py`、`T/test_screening_worker.py`；修改 `O/models/__init__.py`、`O/models/screening.py`、`O/tests/test_screening_run.py`。参考 `W/token_sync_launchd.py` 和 `W/db_target.py`。

**接口**　内部 `_claim_screen_line(now) -> (line_id, lease_id) | None`、`_advance_screen_line(line_id, lease_id) -> dict`。CLI 提供 `python -m optimization_worker.screening_worker --once` 和 `--serve`，安装入口 `python -m optimization_worker.screening_launchd install|stop`。

- [ ] 写 `test_restart_after_commit`、`test_expired_lease`、`test_failed_shop_continues`、`test_cancel_between_steps`，模拟双进程抢占、回执丢失、单店 429 和半途取消。先跑 `"$PY" -m unittest discover -s deploy/mercado/tests -p 'test_screening_worker.py'` 和 ScreeningRunCase 确认失败。
- [ ] 使用独立 launchd 标签 `local.odoo.mercado-screening`。复用本机配置与 db_target 目标校验，进程自动重启，空闲时每 5 秒查看一次队列，有任务连续推进。首版全局最多一家正在读取，按确认时间串行逐店跑完，失败退避时允许下一家执行。任何后台执行均不依赖浏览器、Codex 交互或平台写入权限。
- [ ] 领取使用短事务、FOR UPDATE SKIP LOCKED、120 秒租约和唯一 lease_id。每步单独事务，检查租约、取消状态、发起人有效性、当前公司授权及绑定快照。后台账号仅领取和记录调度状态，业务逻辑使用原发起人权限、限定 allowed_company_ids 并移除浏览器切店上下文。在平台读取前、最终建批前都核对主卖家、站点卖家、站点和物流方式。禁止用 sudo 绕过业务检查。
- [ ] 调用复用的单步执行器，每步最多一次新的筛选读取，保留 ReplayReads、单预览锁和两轮一致性验证。以相同事务提交 checkpoint 与进度，最终保存批次、子任务完成标记。抢占者先读已提交的 batch_id，有结果仅回填状态。运行中已有步骤允许完成，取消在步间生效，已落库结果不能标记为未执行。
- [ ] 网络超时、429、5xx 只对故障店最多自动重试 3 次，延迟 30、120、300 秒，平台要求更长等待时取较大值。保留原有失败后清空不完整观测的语义；单纯进程退出则接续已提交的有效 checkpoint。step_in_progress 只等待，不计失败。权限或身份不符、全量分页校验失败、超出 1000 条、检查点超过两小时均停止该店并说明原因。检查点过期可显式选择同一时间段重新采集，换绑必须新建预览。
- [ ] 保存开始、操作者、店铺、阶段、读取数、异常码、重试次数、心跳、批次 ID。不要写原始响应或令牌。服务失联时展示最后一次心跳和恢复提示；恢复时只回收过期租约。用隔离库两个进程模拟同一子任务，断言只有一个批次。
- [ ] 重跑测试，再执行 `"$PY" -m unittest discover -s deploy/mercado/tests -p 'test_screening_resume.py'`。通过后提交 `Advance screening runs under the initiating user with recoverable leases`。

### Task 5　批量筛选界面与结果

**文件**　新增 `O/static/src/screening_run.js`、`O/static/src/screening_run.xml`，修改 `O/__manifest__.py`、`O/static/src/workbench.js`、`O/static/src/workbench.xml`、`O/static/src/workbench.scss`、`O/models/screening_results.py`、`T/test_workbench_actions.mjs`、`T/test_workbench_ui.mjs`、`O/tests/test_workbench_browser.py`。

**接口**　新增组件 `ScreeningRunPanel`，接收 currentShopId、stores、onOpenBatch(shopId,batchId) 和 onClose。只调用任务 3 的公开接口。可在“优化批次”中切换“当前店铺批次”和“我的批量筛选”。

- [ ] 写 `bulk_select_does_not_switch_header`、`failed_is_not_zero`、`all_existing_opens_results` 与浏览器测试 `test_four_shop_partial_retry`。运行工作台与浏览器测试确认失败。
- [ ] 首屏显示勾选店铺、全选可用店铺、库存比较符与件数、销量比较符与件数或不限、时间范围、不断码。默认只选当前店，阈值由运营填写。提供“一键套用上次示例”仅填入库存 >15、近 7 天销量 <3。选择店铺不改顶部。使用 crypto.randomUUID 生成本次请求键，超时后保留原键。条件改变即废弃旧预览。
- [ ] 预览展示本机编号、站点、店铺数、边界转换、统计口径、精确起止和本地写入范围。按钮为“确认筛选 N 家店铺”。重复点击锁定，确认后进入总任务详情。轮询仅查询状态，每 5 秒一次，切出页面、卸载、终态时停止，刷新可从历史重新打开。
- [ ] 汇总按“店铺｜阶段｜已读取｜已评估链接｜命中变体组｜新建｜已有｜待核对｜异常明细｜批次｜操作”逐行显示。使用 screening.line 的 created、existing、unresolved 直接分类。旧 result_counts.existing 包含 unresolved，展示已有时扣除 unresolved。按命中=新建+精确已有+待核对校验；unknown 作为诊断条数单列。不要把旧 outcome.matched 当命中总数。没有最终结果的格子显示横线。原批次页面同步修正展示，保留原接口兼容。
- [ ] 支持单店失败重试、取消未完成任务、查看结果和返回总任务。只对可访问的已完成行显示“切换至 #店铺并查看批次”，切换成功后按 shop_id 和 batch_id 重新校验；无新建记录时默认仍打开冻结的筛选结果。全局统计只累计已成功且可访问的行，没有权限的行不计入总数。
- [ ] 重跑 `run_workbench_suite` 与 `run_store_suite optimization_browser`。实测切店、刷新、离开页面重进，并截图核对失败行提示。提交 `Add a multi-store screening form, progress and per-store result links`。

### Task 6　灰度与回退

**文件**　新增 `deploy/mercado/docs/multi-store-screening.md`。修改 `O/models/store_scope.py`、`O/models/screening_run.py`、`O/tests/test_store_scope.py`。用系统参数 `meli_optimization.store_scope_v2` 和 `meli_optimization.bulk_screening` 控制可见性和服务端新任务准入，默认关闭。后一项依赖前一项。

- [ ] 增加 `test_flags_block_new_runs_not_history`。断言关闭多店后新建和确认被拒绝，已确认任务与历史仍可访问。关切店开关前先停止新建并排空已有任务。原单店 MCP 保持可用。运行对应测试，确认失败后再接入参数判断。
- [ ] 执行下方验收命令。使用隔离库构造 4 店样例，断言一店已有 16 条、新建 0，一店空结果，一店 429 后成功，一店身份改变被拦截。验证重启、重试和权限变化不会串店。文档记录两项参数、进程日志、启动停止与故障处置。
- [ ] 通过后提交 `Gate multi-store screening and document staged rollout`。开发工作树合并到 19.0，部署前检查目标工作目录无未提交变更和数据库备份可用。更新模块、重启本机 Odoo 并确认前端资源更新。只在本机业务环境启用筛选进程，线上授权系统维持原状。
- [ ] 先开切店，依次验证 #1、#2、#1584、#1585 及待归属的清单。核对 #80、#165 与共享图库。再开批量功能做 #1584 和 #1585 的双店预览。真实建批需运营确认具体范围及条件，先跑双店，再扩到四店。记录每店批次、检查点年龄、耗时、读取次数、去重和失败情况；不承诺固定耗时。
- [ ] 回退时关闭批量新建，按需取消或等待当前步骤完成，停止独立进程。保留 run、screening、batch 和 case 记录，回退 UI 时不删除历史数据，不触发平台回写。

```bash
run_workbench_suite
"$PY" -m unittest discover -s deploy/mercado/tests -p 'test_auto_screen.py'
"$PY" -m unittest discover -s deploy/mercado/tests -p 'test_screening*.py'
run_store_suite '/meli_accounts,/meli_optimization,/meli_token_sync'
run_store_suite optimization_browser
git diff --check
```

**完成标准**　四店能单独切换。相同条件一次确认可形成 1 个总任务和最多 4 个成功批次。子任务中断可继续，失败可单独重试，切换页面不能改变目标店铺。所有完成、失败、已有、待核对和未知数据均能追溯，不发生跨店发布。

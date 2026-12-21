# 商品广告与营销活动实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**目标：** 在商品详情中分别查看近七天广告和营销活动，允许运营手动选择已有广告组并报名符合条件的活动。

**架构：** 保留现有工作台，新增独立的广告与活动读取服务、平台能力适配及带回读的操作记录；前端两个子页签独立刷新，页面缓存仅作展示，写入以前置核验和平台回读为准。先完成只读与模拟闭环，再按实际接口和授权逐项启用写入能力。

**技术：** Odoo 19、Python、PostgreSQL、Owl/JavaScript、Mercado Libre 授权接口。

**设计依据：** `docs/superpowers/specs/2026-12-01-activity-ads-design.md`。页面草图为交互依据，示例数据不是实际数据。

## 全局约束

- 当前公司、店铺、站点、商品及变体范围必须由服务端验证；不读取、不写入其他店铺数据。
- 广告数据缺少变体粒度时显示商品级范围和“包含其他变体”；活动按平台实际范围展示并在确认前明确提示。
- 广告和活动各自仅在运营点击刷新后查询；写入前必须独立重新核验。
- 仅支持手动选择已有广告组、报名平台活动；不创建广告组、不改预算、不启停广告。
- 未知、零、空结果、部分结果、查询失败和过期数据必须区分；不凭空推算平台不提供的信息。
- 不把平台请求超时视为失败或成功，不盲目重发；token 不进入日志、回执或测试快照。
- 正式写接口、参数、范围、权限和回读在核实前保持禁用；不为通过测试创建真实广告或活动报名。
- 部署流程：开发工作区提交并推送开发分支 → 部署目录更新该开发分支并部署 → 验证通过后合并主分支；保护已有未提交内容。

## Review Focus

1. 跨公司、跨店铺或跨站点伪造参数：任务 2、4、5 的权限测试必须拒绝。
2. 分页中断或指标缺日：任务 2、3 的测试必须显示部分数据，不宣称完整或补零。
3. 建议价、资格、商品价或影响范围在确认前变化：任务 5 测试必须阻止写入并要求重新确认。
4. 平台已生效但响应丢失：任务 4、5 测试必须回读并避免重复写入；无法判断时保留待核对。
5. 商品已在目标广告组或已报名、双击和并发：任务 4、5 测试必须复用已有结果或阻止重复写入。

## 文件与职责

- 修改 `deploy/mercado/addons/meli_platform_adapter/registry/builtin.py` 和相关 handler：仅注册核实过的能力和权限；复用现有 `ads.item_groups`、`promotions.seller_list`、`promotions.item_candidates`。
- 新建 `deploy/mercado/addons/meli_optimization/domain/activity_ads.py`：数据状态、范围、七日指标和活动分类的纯函数。
- 新建 `deploy/mercado/addons/meli_optimization/models/activity_ads.py`：读取、手动刷新、预检、提交、回读与缓存 RPC；在 `models/__init__.py` 注册。
- 新建 `deploy/mercado/addons/meli_optimization/models/activity_ads_operation.py`：操作状态和并发约束；更新模型注册和 `security/ir.model.access.csv`、必要的公司记录规则。
- 修改 `deploy/mercado/addons/meli_optimization/static/src/workbench.js`、`workbench.xml`、`workbench.scss`：两个子页签、状态和操作弹窗，遵循现有组件样式。
- 新建 `deploy/mercado/tests/test_activity_ads.py`（纯逻辑）；新建 `deploy/mercado/addons/meli_optimization/tests/test_activity_ads.py`（权限、RPC 与模拟平台）；更新对应 `tests/__init__.py`、`deploy/mercado/tests/test_workbench_ui.mjs` 和 `test_workbench_browser.py`。
- 能力核验结果记录于 `docs/superpowers/plans/2026-12-01-activity-ads-capabilities.md`；不保存令牌及用户敏感数据。

### Task 1: 核实平台能力和现有数据身份

**产出：** 能力矩阵：每个读取/写入动作列明官方文档、真实只读响应所证明的字段、身份与粒度、授权、分页、回读、错误与未验证项。特别核实可选广告组列表与加入动作、活动候选/报名、价格和折扣的适用类型，区分 CBT 与站点商品。

- [ ] 检查 `registry/builtin.py`、`models/effect_sources.py`、`models/variant_workbench.py` 的现有调用与权限边界，确定是否可直接复用；广告效果来源仅在可唯一确定商品级身份时可用。
- [ ] 查阅平台官方文档并使用已授权店铺进行只读查询；不输出令牌。记录站点时区、七日数据的字段、活动资格/作用范围以及每项接口的可用性。
- [ ] 对未确认的写能力标记“不可用及原因”，不以假设替代接口验证。若只读能力也不可用，完成可辨识的不可用状态，不阻塞其他能力。
- [ ] 提交能力矩阵，作为后续接口实现的唯一平台依据。

### Task 2: 只读服务、缓存和作用范围

**接口：** `workbench_activity_ads_get(case_id, section)` 读取本地快照；`workbench_activity_ads_refresh(case_id, section)` 显式刷新并返回同一结构，`section` 仅为 `ads` 或 `promotions`。统一返回 `status`、`scope`、`observed_at`、`updated_at`、`complete`、`data`、`reason`；状态区分 `never_loaded`、`ok`、`empty`、`partial`、`error`。失败时保留上次成功内容并标记过期。

- [ ] 在 Odoo 测试加入跨公司/店铺拒绝、商品归属不匹配拒绝、两个分区独立刷新、无缓存不请求平台、刷新失败保留旧数据、分页中断为 `partial` 的测试；运行并确认因功能未实现失败。
- [ ] 实现授权身份解析、独立缓存及上面两个 RPC；基于现有 BFF 的授权与所有权策略，范围无法核实标记 `scope_unknown`。缓存按公司、店铺、站点、商品和分区隔离；变体仅用于展示上下文，不伪造变体级指标。
- [ ] 使用 `python deploy/mercado/tests/run_optimization_odoo.py` 执行 Odoo 集成测试，预期全部通过；提交代码及测试。

### Task 3: 广告指标和活动分类

**接口：** `seven_day_range(now, site_zone)` 返回站点时区前七个完整自然日；`summarize_ads(days)` 返回原始指标、CTR、ACOS、ROAS、完整性与币种；`classify_promotions(rows)` 只按已验证平台字段返回 `enrolled`、`eligible`、`unknown`。

- [ ] 测试午夜与夏令时跨界、缺日、多币种、分母为零、缺失指标、共享广告组歧义；测试明确参加、明确可报名、资格未知、分页不完整，确认不会把店铺活动推断成商品资格。
- [ ] 在 `domain/activity_ads.py` 实现纯函数；复用已验证的站点时区映射和商品级广告来源，商品身份或归因无法确认时显示不可用，不合并不同币种。
- [ ] 使用 `.venv/bin/python -m unittest deploy.mercado.tests.test_activity_ads` 和 `python deploy/mercado/tests/run_optimization_odoo.py` 验证；确认全部通过后提交。

### Task 4: 操作记录与加入已有广告组

**接口：** `workbench_ad_group_options(case_id)` 返回经核验的同店铺同站点可选组；`workbench_ad_group_preflight(case_id, group_id)` 返回范围、状态及预检版本；`workbench_ad_group_submit(case_id, group_id, preflight_version)` 返回操作状态和回执。`workbench_activity_operation_reconcile(operation_id)` 仅回读未决操作。

- [ ] 编写模拟平台测试：手动选择、组归属错误、已加入、范围未知、预检过期、双击并发、明确拒绝、超时已生效、超时未生效、状态未知；检查请求只发送一次及相应状态。
- [ ] 实现本地操作记录、服务端权限、目标锁/唯一约束及审计；确认时重新核验并持久化操作，平台受理后回读，不能确认则 `pending_reconcile`。仅在任务 1 核实有可靠写入和回读能力时启用写操作。
- [ ] Odoo 模拟测试通过；记录缺失权限/接口时按钮禁用与原因；提交。

### Task 5: 活动报名

**接口：** `workbench_promotion_preflight(case_id, promotion_id, offer)` 返回平台最新资格、建议值、可输入范围、影响范围和预检版本；`workbench_promotion_submit(case_id, promotion_id, offer, preflight_version)` 使用任务 4 的操作记录及回读机制。`offer` 只接受经核实的价格或折扣字段。

- [ ] 模拟测试参加、可报名、资格待核验、平台建议值可编辑、价格精度/区间错误、资格和建议值变化、全商品变体影响提示、重复报名、并发及未知结果恢复。未知资格禁止报名。
- [ ] 实现活动类型映射和平台规则校验；预检结果与提交时最新值不同时返回需重新确认，不写入。平台不支持的输入方式、权限或范围清楚标记不可用。
- [ ] 运行 Odoo 模拟测试并确认通过；提交。

### Task 6: 工作台界面与交互

**接口：** 前端仅调用任务 2、4、5 的 RPC；进入页签调用 `get`，用户点击刷新调用 `refresh`。操作提示使用服务端返回的范围和预检版本。

- [ ] 为广告/活动切换、缓存与刷新、失败保留旧结果、各状态标签、商品级提示、手动选择组、活动资格分组、建议价修改、确认范围及待核对状态增加 JS/浏览器测试；校验打开页面不触发平台刷新。
- [ ] 按已确认草图实现两个子页签；广告展示七日日期、时区、币种、可用指标与所属组；活动展示已参加/可报名/资格待核验。缺失显示“—”，不展示假数据。
- [ ] 实现确认弹窗、禁止重复点击、页面离开后恢复操作状态；界面只展示可信的活动规则及补贴，无法确认时标记未知。
- [ ] 运行 `node --test deploy/mercado/tests/test_workbench_ui.mjs deploy/mercado/tests/test_workbench_actions.mjs`，及 `python deploy/mercado/tests/run_optimization_odoo.py --http --browser`；修正实际测试运行环境后要求全部通过，提交。

### Task 7: 集成、部署及验收

- [ ] 运行 `python deploy/mercado/tests/run_unit.py`、`python deploy/mercado/tests/run_optimization_odoo.py --http --browser` 和任务 3、6 的专项测试；检查日志无凭证且差异仅包含本需求。
- [ ] 开发分支推送后，在部署目录确认当前分支、工作区和服务状态；通过快进更新到同一开发提交，按项目既有流程升级模块和刷新资产。不得覆盖部署目录未提交内容。
- [ ] 只读端到端验收：指定已授权商品、Black 等变体、七日范围、手动刷新、广告组和三类活动、权限失败/部分数据。核对页面数据与平台响应及范围一致。
- [ ] 真实写操作只在平台能力、权限、作用范围已核实且运营人员在页面确认具体目标后执行；验证提交结果和平台回读。若缺少任一前提，记录未验收项，保留禁用状态，不宣称完整通过。
- [ ] 记录开发分支提交、部署版本、测试证据及仍不可用能力；全部约定验收通过后再合并并推送主分支。

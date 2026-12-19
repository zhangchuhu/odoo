# 普通爆款任务逐词视觉择优 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让普通独立爆款任务先采完当前词要求的所有首页，合并去重后完整处理候选，再按视觉相似度择优录取。

**Architecture:** 在新快照上封存 `homepage-visual-v1`，共用 Worker 的首页证据、批量视觉和图库回执能力。各排序独立保存首页证据，每个词只生成一份候选清单和排名，任务级维护已评和成功集合。Odoo 复算并校验实际名额，旧 `shein-ranked-v1` 及旧普通任务继续按原协议执行。

**Tech Stack:** Python、SQLite、Odoo 19、PostgreSQL、OWL、Node 测试、macOS launchd。

**Spec:** [普通爆款研究按首页评分择优设计](../specs/2026-12-19-homepage-visual-selection.md)

## Global Constraints

- 仅新建的独立爆款研究任务 `research.bestseller`，要求 `card-only-v1`、`continuous-v1`、`full_homepage=true`、`homepage_rounds=true`。旧快照、旧试点、商品链接采集、公司图库、Temu、图片生成和发布保持原行为。
- 一轮对应一个搜索词。SHEIN 依次只采 Most Popular 和 Top Rated 的第 1 页，不采 Recommend。美客多沿用原排序的第 1 页。该词所有指定首页均为 `home_complete` 且证据通过后，合并去重、全量评分、统一录取，先前成功项不回撤。
- K 沿用 `result_limit`。销量沿用 `min_sold`。不新增评价或星级门槛。V ≥ 75 且通过硬条件才可录取，原图适用权重 ≥ 70，候选可核对比例 ≥ 80%。
- 每批默认 1 件，通过批量验证后可设 5 件。无效单件补 1 次。25 分钟停止派发新搜索或评分，30 分钟在安全边界暂停，绝不按未完成的轮次结算。
- 每个阶段只扩大新快照范围，不备份 PostgreSQL 或 SQLite，不运行旧策略对照任务。

## Review Focus

- 最后一件比第一件更像，且 K=1，最后一件必须有机会胜出。见 1.1、1.3。
- 残页、重复分片、迟到回执及跨租约恢复不能提前评分或泄漏名额。见 1.2、1.3、3.1。
- 120 个有效候选超过旧限制，预算耗尽也不能冻结半页排名。见 1.3。
- 第一名图库写入未知或新一轮复用同商品时，禁止超额入库、重复提交或丢失已成功项。见 1.4、1.5。
- 裙套装误作连衣裙、下装被领型规则误伤、墨西哥销量或商品 ID 误读。见 2.1、3.1。

---

## 执行约定与文件边界

基线 `84c5469a5`。按一、二、三阶段顺序执行，每阶段完成本地回归、部署、真实验收和放量后再推进。本文只规划。所有新名称为拟新增，以仓库根目录执行以下命令。W 是研究 Worker，A 是 Odoo 插件，D 是发布手册目录。

```bash
export W=deploy/mercado/optimization_worker
export A=deploy/mercado/addons/meli_optimization
export D=deploy/mercado/docs
export PYTHONPATH="$PWD/deploy/mercado:$PWD/$W/tests${PYTHONPATH:+:$PYTHONPATH}"
PY="$PWD/.venv/bin/python"
git status --short --branch
git rev-parse HEAD
```

下文 `UT 模块名` 对应 `"$PY" -m unittest -v 模块名`，`IT` 对应 `"$PY" deploy/mercado/tests/run_optimization_odoo.py --http --browser`，使用隔离测试库。每项先添加测试并确认指定断言失败，再实现并复跑至全部 OK。每项只暂存列出的相关文件和测试，检查 `git diff --cached --check` 后用所列提交消息执行 `git commit -m`。测试脚本和验收数据均不得包含正式凭证。

## 第一阶段　全面启用 SHEIN US 单件连衣裙

### 1.1 视觉分与确定性排序

**文件**　新增 `A/domain/homepage_selection.py`、`W/tests/test_homepage_selection.py`。修改 `A/domain/__init__.py`。复用 `A/domain/visual_ranking.py`。

**接口**　`score(profile: str, source: dict, candidate: dict, level: str) -> dict`、`ordered_ids(rows: list[dict]) -> list[str]`。输出含资格、分子、原图分母、可比权重、分项、缺失及拒绝原因。

- [ ] 用 `test_visual_ranking.DRESS` 构造 `test_visual_first`。A 销量 5000、V=90，B 销量 100、V=100，二者已过门槛。断言 `ordered_ids([A,B]) == ['B','A']`。测试 74.999 不录取、75 可录取、原图 69 分复核、可比 79% 复核、硬拒不可翻转、同分重排输入结果不变。
- [ ] 运行 `UT test_homepage_selection`，预期缺少新模块。
- [ ] 实现 `dress.v1`，复用 `score_dress` 的归一化、硬判和分项，保留现有 `assess_visual` 的拒绝与复核。只在合格集合按精确分数用 `Fraction(matched_weight,source_weight)` 比较，后续键按设计。旧版 `rank_key`、综合分和历史摘要保持不变。
- [ ] 运行 `UT test_homepage_selection test_visual_ranking test_ranked_pool`。提交 `feat: rank complete homepage candidates by visual similarity`。

### 1.2 让普通新快照可靠进入评分

**文件**　新增 `W/homepage_policy.py`、`W/tests/test_homepage_policy.py`。修改 `A/models/library.py`、`A/models/collection_start.py`、`A/tests/test_collection_start.py`、`W/collector_cli.py`、`W/interactive_dispatcher.py`、`W/research_bridge_protocol.py`、`W/RESEARCH_BRIDGE.md`。

**接口**　`freeze_homepage_policy(record: dict, claim: dict, source: dict | None) -> dict | None`。Odoo 创建快照时写入允许的平台、模板集合、批大小及版本，Worker 生成 `collector_plan.homepage_policy` 后再计算计划摘要。

- [ ] 测试 `test_ordinary_not_pilot`，普通 `card_only_acceptance=False` 的新 SHEIN V5 单件裙得到 `dress.v1`，原快照重领不变。模拟漏传源图、原图摘要冲突、V5 搜索组摘要篡改、未知件数，分别断言补取或拒绝，均不得回落旧流程。运行 `UT test_homepage_policy` 和 IT 确认未接通。
- [ ] 新增 Odoo 参数 `meli_optimization.homepage_visual_shein`，取值 `off/dress/apparel`，默认 off。同步读取 `meli_optimization.homepage_visual_batch`（1 或 5，默认 1）。按平台封存快照顶层 `homepage_selection`，只由服务端写入。模板由封存设计和源图事实共同确定。已知非范围品类继续旧流程，范围内缺证据返回 `source_review_required` 并指明缺项。宿主在计划阶段为普通任务提交结构化源图观察，禁止依赖旧试点 ID 或用户手工标记。
- [ ] 校验公司、任务、快照、请求、输入、源图 SHA、设计、词组摘要、平台、版本、K 和销量门槛。旧快照没有新字段时走原分支。不得同时激活两种排名策略。恢复只读取封存策略。旧 Worker 未退出前不得开启新快照开关。
- [ ] 运行 `UT test_homepage_policy test_shein_round_submit test_ranked_pool` 和 IT。提交 `feat: bind ordinary SHEIN snapshots to a sealed homepage policy`。

### 1.2a 每个 SHEIN 搜索词采集两个排序的首页

**文件**　修改 `W/homepage_policy.py`、`W/ranked_rounds.py`、`W/research_return_bridge.py`、`W/search_term_metrics.py`、`W/shein_round_submit.py`、`W/tests/test_ranked_sort_recovery.py`、`W/tests/test_homepage_policy.py`。复用 `W/shein_extension/sort_guard.js` 和 `W/shein_extension/term_collection.js`。

**接口**　`required_sorts(platform: str) -> tuple[str, ...]`，SHEIN 固定返回 `('popular', 'rated')`，美客多保持原平台逻辑。按词序与排序分别保存断点，按词序合并验收。

- [ ] 新增 `test_two_sort_barrier`。K=1，Most Popular 收到 A、B 后下一步必须是 Top Rated，视觉、提交、图库调用均为 0。Top Rated 返回 B、C 后断言两页证据齐全且未调度第三种排序。四词未满额时仅发出 8 个逻辑首页请求，顺序严格交替，无 Recommend、默认排序或第二页。运行 `UT test_homepage_policy test_ranked_sort_recovery` 确认失败。
- [ ] 快照、计划摘要均包含有序排序列表。沿用排序子作用域、选中标签、列表刷新和截图证明。把对应排序指令传给浏览器，推荐页只允许作为导航起点。新策略不读取旧 `SHEIN_RANKED_SORTS`，不得直接使用旧试点的三排序、部分成功条件或提前冻结分支。
- [ ] 首个排序完成只保存页证据。第二个排序缺失、错误、未刷新、超时或预算不足时暂停或恢复原排序，不换成 Recommend，不结算第一张首页。补测第一种为空、两种都空、第二种中断后重领、重复包、错词错序、旧三排序快照回放。每个词仅在两种排序均完成后记为搜索完成。
- [ ] 运行 `UT test_homepage_policy test_ranked_sort_recovery test_ranked_rounds test_shein_round_submit` 及 `node --test "$W/tests/shein_sort_guard.test.cjs"`。提交 `feat: collect only Most Popular and Top Rated for each SHEIN query`。

### 1.3 整轮封存、批量评分、恢复

**文件**　新增 `W/homepage_pool.py`、`W/tests/test_homepage_pool.py`。修改 `W/card_only.py`、`W/term_search.py`、`W/home_collection_policy.py`、`W/visual_batch.py`、`W/research_return_bridge.py`、`W/archived_recovery.py`、`W/prepared_search_recovery.py`、`W/tests/test_visual_batch.py`。

**接口**　`seal_page(db, scope, index, config, *, fence) -> dict`、`next_page_step(db, scope, index, config, *, fence) -> dict`、`freeze_page(db, scope, index, *, fence) -> dict`。阶段为 `search → visual_batch → round_end`，异常返回 `awaiting_term/reconcile/paused`。

- [ ] 接续 1.2a 的双排序样本，断言合并后只评 A、B、C 各一次，最高分 C 获胜。编写 `test_last_of_120_wins`。K=1，第 1 件 95 分，第 120 件 100 分，前 119 件完成时断言不能提交、不能下载，最终首位为 120。补测同一 ID 跨词只评一次、同图不同 ID 独立、首曝光无图后出现有效卡、空页、分片重复、`shein_partial`、旧租约迟到和倒序批回执。运行 `UT test_homepage_pool` 确认缺少实现。
- [ ] 在 `next_round` 旧排名和 `selected_count` 之前按新策略分派。所有指定排序均有第 1 页完整回执、当前词匹配、无待恢复分片才能封存。读取各排序子作用域及已确认历史，复用 `known_ids`、`qualifying_metrics`、`evidence`。记录全部曝光、排除原因、有效去重清单、证据摘要，按排序顺序和页内位置取首个合格的完整观察。跨词不重评已有结论。残页保留分片，先恢复原词，不能递增词序。
- [ ] 在 Worker 原 SQLite 事务内新增 `homepage_pages`、`homepage_items`、`homepage_batches`。索引分别为任务池＋词序、任务池＋平台商品 ID、任务池＋批次 ID。任务池绑定公司、任务、快照、封存策略与原图。保存当前请求、计划、租约代次和内容摘要，写前后检查 fence。新租约复核原证据后接管，拒绝旧租约写入。重复相同包返回原回执，内容变化进入对账。
- [ ] 复用 `visual_batch_next/save` 的逐项图片 SHA、receipt_id、submission_id、批次绑定。新分支只从当前清单取 1 或最多 5 件，尾批可不足。禁止按返回顺序匹配。合法项单独持久化。缺项、重项、串图只补异常项一次，仍失败暂停。模型明确未知走复核。按 ID 集合验证全部结论，禁止通过总数相等或 `save_all` 提前出结果。
- [ ] 维护有效耗时、在途请求和每批续租。25 分钟不派新搜索或评分，收在途结果后未完成的轮次暂停，已完成整轮评分的任务可继续入库。30 分钟停止派新图库操作。显式恢复按唯一恢复标识追加 25/30 分钟窗口，重复恢复不叠加。处理未明写入后从缺项继续，不能因重启清空计时。测试 1499/1500/1800 秒、重启、取消、第五件漏项、续租中断、N=0。
- [ ] 运行 `UT test_homepage_pool test_visual_batch test_term_search test_card_only test_ranked_rounds test_shein_round_recovery`。提交 `feat: seal each complete homepage and finish all visual decisions before selection`。

### 1.4 Worker 自动交接和图库补位

**文件**　修改 `W/homepage_gallery.py`、`W/visual_v3_finalize.py`、`W/shein_round_submit.py`、`W/research_return_bridge.py`、`W/research_result_candidates.py`、`W/candidate_image_upload.py`。新增 `W/tests/test_homepage_handoff.py`。

**接口**　`homepage_gallery.next_slot(order: list[str], remaining: int, receipts: dict) -> dict` 返回 `next/reconcile/page_done`。`homepage_gallery.close_page(db, scope, index, receipts, *, fence) -> dict` 返回 `search/finished/reconcile`。

- [ ] 编写 `test_confirmed_counts_only`。K=2，分数 81、76、96、89，先请求 C。C 未知时不补位，明确失败后 D、A 依次成功，断言成功集合为 D、A 且没有 B 的下载请求。再测本轮仅 D 成功、下一词重复 D 和新增 E，只补 E。运行 `UT test_homepage_handoff` 确认失败。
- [ ] 新版本绕开 `save_all`、全局 `frozen` 和 `advance_homepage_round` 的视觉计数。对每轮先生成 `page_manifest`，含指定排序列表、各排序独立的第 1 页证据及摘要、词序、策略、源图、证据摘要、应评 ID、逐项结论、合格全序、已成功集合摘要与剩余名额。候补只进入证据，实际图库队列按槽位发放。N=0 仍有清单。禁止把非末词满额预测当作终局。
- [ ] 复用 V5 的 `stamp_ready`、原始观察时间、新旧租约隔离和提交意图。在最后一批返回或整轮无候选确认时由 Worker 自动推进，重复轮询不得重新提交。SHEIN 每词两页共用一次提交，按轮生成独立的幂等键，绑定任务、计划、词序和清单摘要。回执未知先对账，提交成功再发图库。原始证据超过既有 24 小时校验窗口时标记过期，按原词重新采证，保留已确认入库记录。
- [ ] 逐件核实图库回执，失败记录原排名、原因和替补 ID。只允许明确终态失败或既有合法跳过触发替补。`close_page` 以已确认成功 ID 并集判满，保留 `carry_forward` 原图和上传回执。未满且有下一词时推进一次，最终报告只含入库成功者，证据独立保留。
- [ ] 运行 `UT test_homepage_handoff test_shein_round_submit test_shein_round_integration test_shein_round_recovery test_research_return_bridge test_ranked_gallery`。提交 `feat: automatically submit scored pages and fill confirmed gallery slots`。

### 1.5 服务端复核与工作台

**文件**　修改 `A/domain/contracts.py`、`A/domain/homepage_selection.py`、`A/models/library.py`、`A/models/optimization.py`、`A/models/workbench.py`、`A/static/src/workbench.xml`、`A/static/src/workbench_helpers.js`、`A/tests/__init__.py`。新增 `A/tests/test_homepage_selection_odoo.py`、`W/tests/homepage_selection.test.cjs`。

**接口**　`verify_page(manifest: dict, expected: dict, confirmed: set[str]) -> bool`、`verify_slot(manifest: dict, receipts: dict, identity: str) -> bool`。服务端按快照版本分派，保留旧版 `valid_manifest` 和 `valid_slot` 的限制。

- [ ] 测试 `test_no_unverified_slot`，删除最后一件、伪造排名、篡改来源、跨公司、超 K、伪造跳过、同名额并发提交应拒绝，重复原请求只返回原回执。测空页后继续、任务最终不足和旧样本反序列化。运行 IT 和 `node --test "$W/tests/homepage_selection.test.cjs"` 确认失败。
- [ ] 对 SHEIN 新策略严格验证两个排序的顺序与完整回执，缺页、重复、推荐页替代均拒绝。比对封存首页商品及排除记录和全部结论集合，复算资格及顺序，校验页摘要链和任务实际成功记录。原子校验下一槽位，按原请求幂等写入。新协议仅接受新快照，不能通过删除清单回到旧校验。使用既有 JSON 证据和按页引用，列表只返回摘要，明细按权限按页读取，禁止把评分写成商品固有属性。
- [ ] 显示“第 1 词 · Most Popular 已完成 · Top Rated 采集中”，两页完成后显示“第 1 词 · 首页 2/2 · 已处理 23/38 · 合格 6 · 尚未录取”，冻结后显示“本轮排名已确定 · 已入库 1/3 · 正在递补”。可展开查看各项得分、落选原因和入库回执。进度区分候选结论、图库成功及暂停原因，0/0 只用于证实的空页。覆盖超过 100 件、等待核实、无评分历史。
- [ ] 重跑 IT 及 `node --test "$W/tests/homepage_selection.test.cjs" "$W/tests/shein_ranked_workbench.test.cjs"`。提交 `feat: verify homepage evidence and show decisions separately from gallery success`。
- [ ] 执行下方发布流程，完成第一阶段验收。打开 `dress` 覆盖全部符合条件的新普通单件裙任务。

## 第二阶段　推广 SHEIN 其他服装品类

### 2.1 扩展可复算的品类模板

**文件**　新增 `A/domain/homepage_profiles.py`、`W/tests/test_homepage_profiles.py`。修改 `A/domain/homepage_selection.py`、`W/homepage_policy.py`、`W/visual_batch.py`、`W/interactive_dispatcher.py`、`W/RESEARCH_BRIDGE.md`、`A/tests/test_homepage_selection_odoo.py`。对照 `W/visual_profile.py`、`W/visual_v2_rules.py`、`W/skirt_set_visual.py`。

**接口**　`resolve_profile(category: str, components: object) -> str | None`、`normalize_observation(profile: str, raw: dict) -> dict`。统一返回标准特征值、明确无、不适用、未知四种状态。

- [ ] 编写 `test_category_matrix`，断言各模板满分为 100，裙套装误作连衣裙、短裤误作长裤、缺下装、纯下装无领型分别为拒绝、拒绝、复核、不扣分。上装相同但下装不同应拉开分数。串模板字段拒绝。运行 `UT test_homepage_profiles` 确认失败。
- [ ] 按设计表实现 `pants_set.v1` 对应 `womens_pants_set/womens_shorts_set`、`skirt_set.v1` 对应 `womens_skirt_set`、`top.v1` 对应 `top/blouse/shirt/vest`、`bottom.v1` 对应 `pants/shorts/skirt`。上下装分字段，件数及子类单独验证。模板枚举固化，按已有视觉档案归一化，未识别标签记未知。禁止假定所有商品都是单件裙或用裙长映射裤长。旧规则与新规则取更严格的资格。
- [ ] 模板 ID 和版本入摘要，Worker 上传各模板观察，服务端独立复算。增加 `meli_optimization.homepage_visual_profiles` 作为 `apparel` 下可独立关闭的附加模板白名单，默认空，单件裙维持开启。未知品类给出“当前品类尚未启用评分”，已覆盖但证据不足显示“待补原图特征”。
- [ ] 运行 `UT test_homepage_profiles test_homepage_pool test_homepage_handoff test_visual_v2_rules test_shein_four_groups` 和 IT。提交 `feat: score sets tops and bottoms using category-specific observations`。
- [ ] 依次放开裤装套装、裙装套装、上衣、单下装，每个模板达标再开下一项。不能用单件裙的验收结果替代其他模板。

## 第三阶段　美客多墨西哥站

### 3.1 平台适配和自动提交

**文件**　新增 `W/mercado_homepage.py`、`W/tests/test_mercado_homepage_selection.py`。修改 `W/homepage_policy.py`、`W/card_only.py`、`W/term_search.py`、`W/research_bridge_protocol.py`、`W/interactive_dispatcher.py`、`W/research_return_bridge.py`、`W/research_result_candidates.py`、`W/candidate_image_upload.py`、`A/models/library.py`、`A/tests/test_homepage_selection_odoo.py`。自动交接共用部分从 `W/shein_round_submit.py` 提取至 `W/homepage_submit.py`，保留旧入口。

**接口**　`mercado_homepage.verify_round(record: dict, claim: dict, page: dict) -> dict` 返回平台、词表摘要、商品及完整页凭据。`homepage_submit.submit_ready(store, record, claim, step) -> dict` 按平台验证后复用 1.4。

- [ ] 编写 `test_mercado_partial_never_scores`，多次恢复后 `mercado_partial` 仍不得触发视觉。测 `1,200 vendidos`、`1.200 vendidos`、缺失、冲突、模糊标签，已知千位均为 1200，未知不得过门槛。同一 MLM 商品不同跟踪链接跨词只评分一次，不同商品同图分别计数。运行 `UT test_mercado_homepage_selection` 确认失败。
- [ ] 仅允许 `mercado-libre-mx`、`card-home-v4` 和已封存西语词表。按原有商品链接与卡片 ID 解析校验真实商品，目录 ID 不能替代商品 ID。复用 `mercado_sales_label` 和 `resolve_sales`，保留原文、下界和 MXN。缺星级或评价维持首页规则。查看首屏、懒加载、页尾和重试回执，完整性不足停在原词。
- [ ] 放开新版本源图协议的指定平台，按真实平台拼接回执身份，替换新路径中硬编码的 `shein-us:`。独立校验美客多请求、词序、时间、任务租约、变体及原图回执，禁止假冒 SHEIN V5 绑定。复用共同页面状态机、分数、递补和进度，保留旧 SHEIN 拒绝其他平台的测试。
- [ ] 新增 `meli_optimization.homepage_visual_mx`，取值为 off 或模板 ID 逗号列表，默认 off，按已验收模板名单逐项开放，独立于 SHEIN。测试同模板同特征跨平台 V 相同、第二词补位、首位回执未知、登录中断后恢复、无合格商品。
- [ ] 运行 `UT test_mercado_homepage_selection test_homepage_handoff test_card_only test_term_search test_shein_round_integration`、`node --test "$W"/tests/mercado*.test.cjs` 和 IT。提交 `feat: enable verified page selection for Mercado Libre Mexico`。
- [ ] 执行第三阶段发布和真实验收，美客多独立关闭时确认 SHEIN 的版本和行为不变。

## 每阶段共用的部署、验收及回退

**交付物**　第一阶段新增 `D/homepage-visual-selection-release.md`，第二、三阶段追加实际模板、参数、验收记录。操作参考[既有 V5 发布手册](../../../deploy/mercado/docs/shein-four-search-groups-release.md)的 D1–D6、D10–D12 和[自动交接手册](../../../deploy/mercado/docs/shein-auto-round-submit-release.md)的在途检查。不要重复安装旧版本或重设 V5 开关。

### 发布前检查

- [ ] 每阶段在开发树执行以下命令。要求零失败，浏览器用例实际运行，差异检查无输出。另在空白隔离集群安装上一发布版，切至候选版升级 `meli_optimization`，重放旧普通、旧试点及新任务，核对结果、回执和权限。禁止连接正式库跑测试。

```bash
"$PY" -m unittest discover -s "$W/tests" -p 'test_*.py'
node --test "$W"/tests/*.test.cjs
"$PY" deploy/mercado/tests/run_optimization_odoo.py --http --browser
git diff --check
git status --short --branch
```

- [ ] 固定候选提交 NEW，检查正式目录 `/Users/hugo_1/Workspace/PythonProject/odoo`、本地 `19.0`、`origin/19.0` 和候选提交的祖先关系。只允许发布已验证的差异。运行目录若有独立改动或分叉，先集成、重新验证，不强制覆盖。记录旧提交、开关、进程工作目录和版本。
- [ ] 正式环境按 D2 验证 `db_target.CLOUD` 和数据库 `mercado`，确认 launchd 的 `local.odoo.mercado` 与 `local.odoo.optimization-research-host`、研究 scoped 模式、浏览器能力及 V5 自动提交。核对数据库和本地账本的未结束请求、租约及待对账写入。暂停入口，排空在途，先停研究进程再停需要重启的 Web。
- [ ] 按 D5 快进正式分支。涉及模型或资源时使用 D5 的正式配置只升级 `meli_optimization`，不改旧任务数据。先启动兼容新旧协议的 Odoo，检查登录页、工作台及资源，再启动 Worker，检查心跳、视觉和浏览器回执。确认扩展能识别 Most Popular、Top Rated 并分别回传切换后的列表证据。未修改且能力验证通过则无需重载。不得把 `SHEIN_RANKED_SNAPSHOTS` 改成 all。

### 启用和真实任务验收

- [ ] 在正式 Odoo 的系统参数中按下表设置并回读，使用已授权的普通采集入口直接创建新快照。`meli_optimization.homepage_visual_batch` 默认 1，合法值 1、5，其他值回退 1。本阶段相关开关的实际有效值都写入本次发布记录。正式首单保持 `card_only_acceptance=False`，不能只验证试点入口。

| 阶段 | 新快照开关 | 建议真实样本与最低验收 |
|---|---|---|
| 一 | `homepage_visual_shein=dress` | 单件裙 K=1 和 K=3 各一条，每词核验两页，至少一轮有多名合格者。复算首位、顺序、自动交接及图库回执。通过后保持对全部新单件裙开放 |
| 二 | `homepage_visual_shein=apparel`，`homepage_visual_profiles` 按逗号分隔逐个加入 `pants_set.v1,skirt_set.v1,top.v1,bottom.v1` | 每个模板至少 1 条 K=2 普通任务。每个模板均验证双排序，重点核对分体结构、上下装、上衣领型与下装无领型。单件裙回归通过 |
| 三 | `homepage_visual_mx` 从 `dress.v1` 开始，按逗号分隔加入已验收模板 | 墨西哥站单件裙 K=1、套装 K=3 各一条，其余每个拟开放模板至少一条。核对 MLM 身份、销量、整页回执、西语词序和原图入库 |

表中参数均加 `meli_optimization.` 前缀。样本使用授权的真实商品，不修改旧任务，不人为制造正式网络故障。真实页面无竞争候选时标为“未覆盖”，换真实样本补足。稀有异常由隔离回放覆盖，分别记录实测和模拟结果。

- [ ] 验收每轮都核对事件顺序 `该词全部指定首页完成 → 合并去重 → 首次候选视觉请求 → 最后一项结论 → 冻结排名 → 自动提交确认 → 首次图库请求`。用事务序号处理同秒事件，整轮无候选免视觉和下载，无合格项免下载。按曝光重建 N，核实逐项终态、原图特征和分数。校验实际入库等于按序剔除已证实失败后的前 R 件，跨轮成功数不超 K。全程无人工提交、重复导入、越权或异常租约丢失。
- [ ] 记录每条任务的提交号、快照号、任务号、平台、模板、关键词序号、实际排序名称、各页回执、跨排序重合数、K、卡片数、有效唯一数、N、已评分、复核、不可用、合格、入库、替补、未决、采集/视觉/图库耗时。业务抽查入选与最高落选图，硬冲突误录、顺序错误、未完成整轮就录取任一出现即停止扩大并修复复验。
- [ ] 五件批量单独验收。使用同一批至少 50 张已标注的历史候选在隔离环境比较单件和五件批量，要求零串图、逐件录取资格一致率 ≥95%、单件中位耗时下降 ≥25%。通过后才开放 5，首个真实批次核对逐图绑定。未通过继续单件全评，不缩减候选。
- [ ] 将脱敏结果写入发布记录。按 D10 正常推送已验收的 `19.0`，校验远端 SHA。发布后 5 分钟、30 分钟及下一业务日检查未决、耗时和实际入库。首批样本用于功能验收，另按模板跟踪人工认可率和未满额率。

### 失败与回退

- [ ] 批量异常将批大小恢复为 1。模板问题只移除对应名单项，第二阶段整体退回 `dress`，第三阶段独立将 MX 设为 `off`。第一阶段核心问题将 SHEIN 设为 `off`。回读确认新快照不再采用故障策略。
- [ ] 已封存任务按原协议续跑或安全暂停，未知操作先对账，保留原排名、成功记录和审计，不清空账本。若代码需要回退，先确保无依赖新协议的在途写入，保留历史读取兼容，使用经验证的逆向提交并重新检查服务。关闭开关不会撤销已入库数据。
- [ ] 修复先增加复现用例，回归通过后用原任务恢复验证，再用新普通任务验收。禁止把人工修改状态或重复新建任务当作原任务恢复成功。

## 工期预估

在现有采集、视觉和图库协议可复用的前提下，第一阶段约 4–6 个工程日，第二阶段 3–5 个工程日，第三阶段 2–4 个工程日。合计约 9–15 个工程日，不含等待真实样本、平台登录验证和人工标注。优先交付单件评分和 SHEIN 双排序完整闭环，五件批量不阻塞逐词择优。

# SHEIN 独立爆款采集关键词研究 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让关键词研究产物决定同款搜索的首轮和扩展词，按词核对效果，避免无联想时只围绕一个装饰特征搜索。

**Architecture:** 在现有 seal_suggestion_plan 中增加仅对试点生效的 v4 选词器。冻结完整顺序、来源与证据，沿用现有浏览器、任务租约及 Odoo 进度协议。用离线报告给下一批任务提供调整建议，视觉实验独立进行。

**Tech Stack:** Python 3、unittest、SQLite、Odoo 19 现有只读报表。

**Spec:** [需求、#834 运行证据及验收标准](../specs/2026-12-18-shein-keyword-research.md)

## 2026-12-19 开发验收记录

五阶段代码与离线验证已完成。试点默认关闭，尚未在运行分支执行新采集。

|核验项|结果|
|---|---|
|#834 第 5 次领取的原图、关键词和快照在临时账本中重新绑定|首轮 3 词及扩展 6 词按预期返回。6 条研究原词、2 条组合词、1 条简化词，未伪造平台联想|
|采集入口集成测试|模拟首页覆盖全部 9 词，按词保存，换租约保持顺序，搜索词用尽后停止|
|Odoo 只读核对旧任务|510 件去重，258 件数值达标，255 件已判，196 件拒绝，59 件待复核，0 件入库|
|原视觉判定回放|255 条记录均与归档一致。仅变更组件适用性后，模拟 36 件通过，未写回|
|候选首图逐张核对|36 张中有 2 张可见明显衬衫翻领。蓝色条纹款腰部有褶皱，未确认前排扣。酒红色款可见前排扣，但袖型、开衩与原图有差异。暂不修改正式视觉规则|

独立审查后补充了英文品类词序、装饰扣与否定描述、短袖和复数联想、原图摘要、联想观察缺失、首批超时、零已判首页的回归测试。绑定时也核验整张词表摘要，避免在开始执行前漏掉扩展词变更。v4 单独解析有截图凭据的联想原文，旧版本继续使用原来的联想排序。真实平台效果仍需按文末步骤开展配对试验。

## Global Constraints

- 从本地 `19.0` 开发，基线 `58e74f519`。本文在方案工作区，执行前确认代码版本。所有命令从仓库根运行。无需更换 Chrome 扩展、修改数据库结构或重跑历史任务。
- 试点只含 SHEIN US 首页直采衬衫式连衣裙。沿用 #833 生产者、`keywords[{text,evidence_ids}]`、`partial` 和 `empty` 契约。现有 `library.py::_run_derived` 对空结果停止派生。无需为关键词任务多取快照。
- 3 个不同首轮词，最多 6 个扩展词，每词 1 个首页。尊重原任务阈值和名额。颜色尺码不进入实搜词。未观察到的联想不得标为平台来源。
- 恢复只消费已封存列表，不修改已确认批次、旧策略、已归档结果或历史视觉证据。无租约不得写入。验证码、页面阻塞、浏览器失联不属于无联想。
- 选词上线与视觉规则上线分开。首版只允许离线模拟视觉变化，不降低现有入库条件。

## Review Focus

1. 同款同公司不同快照误引用产物。任务 1 拒绝绑定不一致和摘要篡改。
2. 联想中夹杂颜色、婚礼场景、错误品类或风格追加词。任务 2 核对原文及每项属性。
3. 候选不足、同义重复或刚好与三条种子乱序重合。任务 2 保证能通过现有计划校验。
4. 开关关闭、租约更换、读图证据过期后继续执行。任务 3 验证同序恢复和过期保护。
5. 重复商品、未搜索、未知组件导致误算词效。任务 4 复原历史漏斗，任务 5 隔离视觉模拟。

---

## 文件与运行方式

下文 W 为 `deploy/mercado/optimization_worker`，S 为 `deploy/mercado/scripts`。每项测试命令可共用以下设置。

```bash
W=deploy/mercado/optimization_worker
S=deploy/mercado/scripts
export PYTHONPATH=deploy/mercado:deploy/mercado/optimization_worker/tests
export PYTHONDONTWRITEBYTECODE=1
```

|文件|职责|
|---|---|
|W/shein_research_terms.py，新增|核验归档产物、属性提取、确定性选词与来源|
|W/home_suggestion_bootstrap.py|试点分流、冻结、重试、扩展、恢复|
|W/research_return_bridge.py|核验执行词与来源，不扩大进度协议|
|W/RESEARCH_BRIDGE.md|说明 v4 顺序、回退和排障|
|W/search_term_metrics.py，新增；S/report_home_search_terms.py|按首次发现归因、导出盲评清单和词效|
|S/replay_dress_components.py，新增|只读复现和单变量视觉模拟|
|W/tests/|以下同名测试及脱敏固定样例|

### Task 1 · 从当前任务提取可用研究词

**Files:** 新增 W/shein_research_terms.py、W/tests/test_shein_research_terms.py、W/tests/fixtures/shein_shirt_dress.json。

**Interfaces:** 输入 host record、当前 claim、validate_profile 已通过的 profile。输出 `research_inputs(record: dict, claim: dict, profile: dict) -> dict`，含 `artifact_id, digest, facts_digest, attributes, accepted, rejected`。每条候选保留 1 起始序号、原文、规范属性集合，拒绝项带原因。集合序列化前排序。

- [x] **1.1 写失败测试。** 用 #831 的 11 个视觉字段、#833 的 24 条词和 #834 的 profile 制作脱敏 JSON。替换真实 ID、图片引用和摘要，不带原图、用户、令牌或业务链接。测试类 ResearchInputsTests 覆盖以下断言。

```python
# 每个用例从同一份 fixture 深拷贝 record、claim、profile
self.assertEqual(len(self.words), 24)
self.assertIn("button front maxi dress", self.accepted_texts)
self.assertNotIn("light pink dress", self.accepted_texts)
self.assertNotIn("gold button dress", self.accepted_texts)
self.assertEqual(self.rejection("pink dress"), "color_size")
self.assertEqual(self.rejection("silk dress"), "unsupported")
# 分别更改 snapshot_id、company_id、case_id、引用 ID、payload 内容或证据引用
with self.assertRaises(ValueError):
    research_inputs(tampered, self.claim, self.profile)
```

- [x] **1.2 运行** `.venv/bin/python -m unittest optimization_worker.tests.test_shein_research_terms.ResearchInputsTests -v`，预期新模块导入失败。
- [x] **1.3 实现输入核验。** 以 claim.payload 指定的 facts_artifact_id、keywords_artifact_id 查 context.artifacts。比对 record.payload、snapshot_id、site_id、公司、case、str(artifact_id) 与 canonical_hash(payload)。沿用上游归档的快照绑定，产物本身没有 snapshot_id，不自行按时间找“最近一条”。复用 handlers.keyword_visual_facts。证据 ID 必须属于相应产物。有效但无可用词返回空候选，引用错误或证据失配抛 ValueError。
- [x] **1.4 实现短语解析** `parse_term(text: str, supported: set[str]) -> tuple[tuple[str, ...], str]`。沿用 home_suggestions._normalized 和 query_terms.contains_color_or_size，先检查原文再解析。必须有完整 dress/dresses。按最长短语归并，词典外词元整条拒绝，原因依次为 invalid_text、color_size、category、unsupported、contradiction。只接受下表属性，要求 #831 和 profile 均支持。英文 profile 从 selling_point_codes、construction、defining_features、subtype、silhouette 取证，不把 query_seeds、style 当独立事实。

|属性|中文视觉字段示例|英文特征与候选同义表达|
|---|---|---|
|shirt|衬衫式翻领、衬衫式尖翻领|shirt collar、shirt dress、collared shirt dress、shirt_collar|
|button|前中单排纽扣、前排扣|button front、button down、button_front|
|belt|腰带|belt、belted|
|short|短袖、及肘短袖|short sleeve、short sleeves、short_sleeve|
|maxi|及踝、及地、长裙|ankle length、maxi、maxi_length|
|aline|A 字形、A 字裙|A-line、a_line|

标准化时保留 dress 为品类，重复同一属性只记一次。否定词、长短冲突、只有装饰纽扣或只有尖领均不得补出前排扣或衬衫领。所有渲染属性还要有至少一条通过的研究词作证。首期不扩展无词典支持的候选。

- [x] **1.5 重跑 1.2**，应全部通过。检查有效 partial 能进入排序，empty 不产生候选。
- [x] **1.6 提交** `git add "$W/shein_research_terms.py" "$W/tests/test_shein_research_terms.py" "$W/tests/fixtures/shein_shirt_dress.json" && git commit -m "Validate archived SHEIN dress keyword evidence"`。

### Task 2 · 用研究词和真实联想生成可复现计划

**Files:** 修改 W/shein_research_terms.py、W/tests/test_shein_research_terms.py。复用 W/home_suggestions.py、W/visual_profile.py 的现有函数。

**Interfaces:** `dress_queries(inputs: dict, ranked: list[dict], profile: dict) -> list[dict]`。每行含现有 text、source、added_attributes，可选 observed_text、position，以及内部 audit，记录 origin、keyword_indices、attributes、slot。返回空列表代表不适用 v4。

- [x] **2.1 写 QueryOrderTests。** 把需求中的九词表逐字写入 EXPECTED，禁止从实现反推。覆盖联想可用、无联想、原始与追加风格不同、同义乱序、缺失腰带和短袖、颜色尺码、种子排列、候选不足。

```python
self.assertEqual([row["text"] for row in rows], EXPECTED)
self.assertEqual([row["audit"]["origin"] for row in rows[:3]],
                 ["combined", "keyword", "keyword"])
self.assertEqual(rows[-1]["text"], "dress")
self.assertTrue(all(row["source"] != "platform_suggestion" for row in rows))
self.assertEqual(dress_queries(self.only_category, [], self.profile), [])
```

- [x] **2.2 运行** `.venv/bin/python -m unittest optimization_worker.tests.test_shein_research_terms.QueryOrderTests -v`，预期缺少 dress_queries。
- [x] **2.3 实现固定顺序。** 结构组合依次为 shirt+button、button+maxi、short+belt+shirt、shirt、belt+maxi、aline+maxi、short+maxi、maxi、纯品类。使用需求表的英文自然语序。缺属性则跳过该组合。若只有 button 没有 shirt，允许在首轮不足时补 button front dress。仅有 shirt 这一种结构且其他条件不足时允许补 belted shirt dress 或 short sleeve shirt dress，仍缺 3 个有属性的词则返回空列表。补位只用已核实属性，放在纯品类前。首轮必须至少 1 个结构词直接来自研究原词或等义联想。最多 8 个有属性的词，末尾保留 dress。若首三条全无直接采用的结构词，则将最前面的直接结构词与第 3 条互换。
- [x] **2.4 实现来源优先级。** 每个组合按完整属性集合去重。对 rank_shein_suggestions、constrained_suggestions 的输出取 observed_text 或原始 text 再解析，必须在有证据的原文中逐字出现。同组合先取真实联想原文，按 position 升序、文本升序打破平局。其次取研究原文，按词数、原序号升序。最后用最少条研究词组合或简化，同样按序号打破平局。只有纯平台原文 source=platform_suggestion，其他都用 image_fallback，内部 origin 细分 observed、keyword、combined、relaxed。未知附加词一律拒绝。无合法联想不得编造 position。
- [x] **2.5 调用** `matches_plan_queries(profile, 'shein-home-v1', texts[:3])`。若三词仅是种子乱序且校验失败，按原 query_seeds 顺序重排这三条并保留证据映射。仍不合法则返回空列表。检查全表规范化去重、无颜色尺码、长度和预算。
- [x] **2.6 重跑 2.2 及** `.venv/bin/python -m unittest optimization_worker.tests.test_home_suggestions optimization_worker.tests.test_visual_profile_local`，预期全绿。
- [x] **2.7 提交** `git add "$W/shein_research_terms.py" "$W/tests/test_shein_research_terms.py" && git commit -m "Compose ordered shirt dress queries from verified research terms"`。

### Task 3 · 接入真实采集、续跑与回滚

**Files:** 修改 W/home_suggestion_bootstrap.py、W/research_return_bridge.py、W/RESEARCH_BRIDGE.md、W/tests/test_home_suggestion_bootstrap.py、W/tests/test_research_return_bridge.py、W/tests/test_direct_collection_dispatch.py。

**Interfaces:** `pilot_enabled(record: dict, claim: dict, profile: dict) -> bool` 和 `validate_v4_selection(selection: dict, record: dict, claim: dict) -> None`，均放在 home_suggestion_bootstrap.py。保持 seal_suggestion_plan、available_expansion 和 restore_home_suggestions 的签名。

- [x] **3.1 添加集成用例。** 沿用 BootstrapTests 中临时 SessionStore、SQLite 和真实截图摘要的构造。用同一份样例分别走无联想和有联想入口，实际绑定计划并驱动 search_next。另测试点关闭、已存在 v2、Mercado v3、非试点品类、恢复到第 4 词、满额早停及联想证据过期。

```python
self.assertEqual(selection["search_term_version"], 4)
self.assertEqual(selection["queries"], selection["search_tiers"][:3])
self.assertEqual([row["text"] for row in remaining], EXPECTED[3:])
self.assertEqual(restored["search_tiers"], selection["search_tiers"])
self.assertEqual(actual_queries, EXPECTED[:len(actual_queries)])
```

- [x] **3.2 运行** `.venv/bin/python -m unittest optimization_worker.tests.test_home_suggestion_bootstrap optimization_worker.tests.test_research_return_bridge optimization_worker.tests.test_direct_collection_dispatch`，预期试点仍为 v2。
- [x] **3.3 接入新任务。** 先验证现有 bootstrap、lease、observations 和 reads，再按需求中的精确范围判断。开关为 Worker 进程环境变量 SHEIN_DRESS_V4_SNAPSHOTS，逗号分隔正整数快照 ID，缺失、格式错误或不匹配均关闭。使用创建后尚未点「一键开始采集」的试点快照，先在执行 seal_suggestion_plan 的进程核对开关可见性。未命中沿用原逻辑。仅当词库有效但没有合规组合时回到 v2，并保存内部原因 insufficient_supported_terms。缺证据、归属异常、未读取且无不可用回执均拒绝绑定。
- [x] **3.4 封存。** v4 保存 profile、queries、search_tiers、constraint_version=1、search_term_version=4、research_meta。research_meta 记录两份产物 ID、摘要、拒绝原因计数及全表 canonical_hash。重入时先校验既有版本、输入、profile、表摘要和首三条，返回原表，不重新排名。沿用恢复中的同任务同快照授权、图片摘要和 24 小时证据时效。配置变化只影响尚未封存的新计划。
- [x] **3.5 接通扩展和进度。** available_expansion 对 v4 只返回 search_tiers[3:] 扣除规范化已搜词，保留 fence。直接首页采集沿用 research_return_bridge.direct_search 和 collector_cli.import_evidence 的完整 tiers。card_progress_report 对 v4 校验查询是原表前缀，缺来源报错，不能默认写成平台联想。Odoo 进度仍只传 text 和 source。核对第 9 词用尽后正常结束，已确认批次没有再次提交。
- [x] **3.6 重跑 3.2 并执行文末回归。** 确认重载关闭开关后 v4 恢复不变，新快照仍走 v2。更新 RESEARCH_BRIDGE.md 的恢复和故障排查说明。
- [x] **3.7 提交** `git add "$W/home_suggestion_bootstrap.py" "$W/research_return_bridge.py" "$W/RESEARCH_BRIDGE.md" "$W/tests/test_home_suggestion_bootstrap.py" "$W/tests/test_research_return_bridge.py" "$W/tests/test_direct_collection_dispatch.py" && git commit -m "Seal and resume keyword-driven SHEIN searches behind a pilot gate"`。

### Task 4 · 按搜索词评估效果，形成下一版顺序建议

**Files:** 新增 W/search_term_metrics.py、W/tests/test_search_term_metrics.py，修改 S/report_home_search_terms.py。保留现有 TASK_ID 调用。

**Interfaces:** `term_report(db, scope: tuple, selection: dict, config: dict, imported: set[str]) -> list[dict]`，scope 为 (request_id, plan_digest, lease_epoch)。`sample_ids(product_ids: set[str], limit: int = 10) -> list[str]`。新增 `recommend_order(rows: list[dict]) -> list[str]` 仅返回建议，不写 Worker 状态。

- [x] **4.1 写 TermReportTests。** 内存数据库构造重复 ID、不同 epoch、一个已判未通过、一个待复核、一个视觉通过但下载失败和一个未执行词。跨词首次出现归因，跨租约读取当前已经恢复的证据。添加阈值边界测试。

```python
self.assertEqual(sum(r["new"] for r in rows), 3)
self.assertEqual(sum(r["visual_pass"] for r in rows), 1)
self.assertEqual(sum(r["imported"] for r in rows), 0)
self.assertEqual(sum(r["pending_review"] for r in rows), 1)
self.assertIsNone(rows[-1]["structure_rate"])
self.assertEqual(rows[-1]["execution"], "not_run")
self.assertEqual(recommend_order(self.two_products), [])
```

- [x] **4.2 运行** `.venv/bin/python -m unittest optimization_worker.tests.test_search_term_metrics`，预期新模块导入失败。
- [x] **4.3 实现只读统计。** 查询 card_v3_queries、card_v3_pages、card_v3_batches、card_v3_visual、card_v3_visual_evidence 时使用完整 scope。每个商品按首次出现的 query_index 归属。numeric 复用 qualifying_metrics，reviewed 为所有已判，pending_review 单列。以 result.matches 中是否含 structure 统计标签一致数，不把标签一致率当人工同款率。imported 只认 Odoo 已入库回执。报告包含 planned、actual、origin、keyword_indices、execution、new、numeric、reviewed、category_match、structure_match、structure_rate、pending_review、reject、visual_pass、imported、unknown_counts、end_reason。已确认首页标 completed，未完成标 interrupted，未执行标 not_run。无分母用 null。旧计划仍输出原有字段。
- [x] **4.4 实现抽样与反馈。** 按商品 ID 的 UTF-8 SHA-256 升序取样，盲评只给匿名样本号、参考图和已保存的候选首图引用，不显示组别与词。每行标注 same、different 或 unknown。按需求文档计算加权命中率。推荐仅在同站点、品类、视觉版本，且每个参与比较的属性组合来自至少 3 款、30 件已判、有盲评、首页完整时产生。按盲评同款率降序、每页新增同款估计数降序、原顺序升序，至少两个可比组合才调序。仅交换参与比较的扩展位置。
- [x] **4.5 重跑 4.2。** 在保留本地账本的只读环境对 #834 核对 510 新增、255 已判、196 拒绝、59 待复核、0 通过。在授权的本机运行目录使用现有查询命令 `TASK_ID=834 .venv/bin/python odoo-bin shell -c .local/odoo.conf -d mercado --no-http < deploy/mercado/scripts/report_home_search_terms.py`。无账本时返回“证据不足”，不得用空数据通过验收。
- [x] **4.6 提交** `git add "$W/search_term_metrics.py" "$W/tests/test_search_term_metrics.py" "$S/report_home_search_terms.py" && git commit -m "Report actual query provenance and first-seen outcomes"`。

### Task 5 · 单件连衣裙视觉阻塞的独立只读验证

**Files:** 新增 S/replay_dress_components.py、W/tests/test_replay_dress_components.py。现有 W/card_sales_v3.py::assess_visual 不动。

**Interfaces:** `replay(source: dict, entries: list[dict]) -> dict`。命令行 `.venv/bin/python deploy/mercado/scripts/replay_dress_components.py --task 834 --epoch 5`。输出 baseline、changed、structure_exact、mismatches 四项聚合值。

- [x] **5.1 写 DressReplayTests。** 覆盖单件、套装、裙长冲突、袖长未知、源图已标不适用、旧证据不一致。断言原始对象逐项不变，非 dress 不模拟，长度冲突仍拒绝，适用袖长不明仍待复核。基线不一致时禁止输出试验结论。
- [x] **5.2 运行** `.venv/bin/python -m unittest optimization_worker.tests.test_replay_dress_components`，预期新脚本导入失败。
- [x] **5.3 实现只读回放。** SQLite 用 mode=ro 读取 research-scoped-worker、research-scoped-host、collector-bindings，按 task、epoch 取唯一请求，核对计划摘要及 scope。用 card_v3_visual_source 和 card_v3_visual_evidence 记录的 primary、secondary、style、strict、rules_version 以及任务 homepage_rounds 逐项重算。仅在基线完全一致后深拷贝原图，将空 components 改为 {"status":"not_applicable","value":null} 作反事实模拟。禁止网络访问、写入历史表、领取任务或生成图库记录。
- [x] **5.4 重跑 5.2 和上述命令。** #834 预期 mismatches=0，模拟 196 reject、23 review、29 competitor、7 highly_similar，模拟通过中的 structure_exact=1。脱敏测试独立运行，不依赖本机生产数据。
- [x] **5.5 决策门槛。** 对 36 个模拟通过的商品逐张核对翻领、排扣、袖长、裙长。若存在误收，不允许直接将所有 dress 的空值改为不适用。后续视觉改动应单独版本化，区分确认为单件、看不清、套装，保留领型和门襟的证据及冲突处理。该决定不阻塞新旧选词的同规则对照。
- [x] **5.6 提交** `git add "$S/replay_dress_components.py" "$W/tests/test_replay_dress_components.py" && git commit -m "Replay single-dress component applicability without changing production verdicts"`。

## 回归、试点与回滚

在上文环境设置后执行。现有 15 个模块在 19.0 基线共 175 项通过，部分测试有未关闭 SQLite 连接的 ResourceWarning。新增三个模块须另跑，不能用基线代替新测试。

```bash
.venv/bin/python -m unittest \
  optimization_worker.tests.test_text_host \
  optimization_worker.tests.test_home_suggestions \
  optimization_worker.tests.test_home_suggestion_bootstrap \
  optimization_worker.tests.test_home_suggestion_checkpoint \
  optimization_worker.tests.test_direct_collection_dispatch \
  optimization_worker.tests.test_direct_collection_submit \
  optimization_worker.tests.test_research_return_bridge \
  optimization_worker.tests.test_term_search \
  optimization_worker.tests.test_card_only \
  optimization_worker.tests.test_card_sales_v3 \
  optimization_worker.tests.test_card_sales_v3_pipeline \
  optimization_worker.tests.test_card_sales_v3_recovery \
  optimization_worker.tests.test_home_collection_integration \
  optimization_worker.tests.test_home_resume_policy \
  optimization_worker.tests.test_visual_profile_local
.venv/bin/python -m unittest \
  optimization_worker.tests.test_shein_research_terms \
  optimization_worker.tests.test_search_term_metrics \
  optimization_worker.tests.test_replay_dress_components
git diff --check
```

- [x] 开发验证先做任务 1～3，再做任务 4。任务 5 可单独验收。所有测试通过、差异检查无输出后才启动试点。
- [ ] 记录试点前版本、配置和在途租约。仅在执行采集的进程空闲后更新代码。先不开开关，确认旧计划仍可恢复，再启用一个新快照。不开启旧任务重采，不直接修改正式任务表。
- [ ] 按需求表对照实际采用词、证据、首三词和下一词。周转时间从创建到结束，单列中断等待。完成一个新样本后再做 5 款配对，运营核对盲评记录。对照组与试验组用同一张源图和参数，分别保留产物摘要；若模型重生成导致输入变化，另做同一固定输入离线对照并注明差异。
- [ ] 任何跨任务引用、证据伪标、重复已确认批次、顺序漂移均立即停止扩大试点。清空 SHEIN_DRESS_V4_SNAPSHOTS，待进程空闲后重新加载。保留 v4 读取和恢复逻辑直到所有已封存任务结束。无须恢复数据库或删除图库。
- [ ] 交付对照表，列出每款每组的实际搜索词、首轮同款率、每页新增同款估计数、通过数、待复核原因、入库数和耗时。按需求中的推广门槛决定保留、调整或关闭。

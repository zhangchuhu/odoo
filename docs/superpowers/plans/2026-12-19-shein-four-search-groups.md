# SHEIN US 四组搜索词 Implementation Plan

> **For agentic workers** — REQUIRED SUB-SKILL — Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal**　让新建的 SHEIN US 独立爆款首页任务最多执行精准、相似款、扩展、兜底各一条搜索词，并能解释每组的来源、成本和产出。

**Architecture**　沿用关键词归档和视觉画像。Worker 在首次封存时生成 V5 四个固定组及一份紧凑的可执行词表，采集、重领、进度和回执共同校验这份词表。Odoo 只接受经过校验的分组统计，原有视觉排名及其灰度开关独立。

**Tech Stack**　Python、SQLite、Odoo 19、PostgreSQL、OWL、Node 测试和现有 Chrome 采集桥。基线为 `e43b3e809`，以下均为待实施步骤。

**Spec**　[四组搜索词设计与样例](../specs/2026-12-19-shein-four-search-groups.md)，另参见[现有视觉评分设计](../specs/2026-12-19-shein-visual-ranking.md)和[关键词归档设计](../specs/2026-12-18-shein-keyword-research.md)。

**部署**　[正式部署与回滚手册](../../../deploy/mercado/docs/shein-four-search-groups-release.md)。完成隔离验证后，正式发布直接为新快照开启 V5。本次部署不备份正式数据库或本地 SQLite 账本。

## Global Constraints

- 仅作用于独立采集、SHEIN US、card-only-v1、shein-home-v1、full_homepage 且 homepage_rounds 的新计划。搜索词版本 5 与采集协议号、视觉规则版本相互独立。不得用协议号 5 表示新词表。
- 不改历史快照、原始事实、已封存词表、租约和公司隔离。V2/V3/V4 恢复遵循旧规则。禁止用三条占位词满足旧校验，禁止把所有平台的长度限制放宽。
- 关键词研究仍可生成多条候选。视觉画像的三个 query_seeds 仍按原角色校验。最终发送到搜索框的查询才受四组限制。不为组词额外调用大模型、访问搜索页或逐个试搜。
- 所有阈值、权重、缺字段处理和上线后观察指标均为建议初值。实施时先用夹具和隔离库验证。文档交付不触发上线。
- 在仓库根目录设置以下变量。文件表中的 W、A、S 均表示这些相对路径。每阶段先写失败用例，确认失败来自目标行为，再实现并复跑。每次提交只暂存该阶段改动，已有其他改动时按块暂存。

```bash
export W=deploy/mercado/optimization_worker A=deploy/mercado/addons/meli_optimization S=deploy/mercado/scripts
export PYTHONPATH=deploy/mercado:deploy/mercado/optimization_worker/tests
export PYTHONDONTWRITEBYTECODE=1
export P=.venv/bin/python
git status -sb
git rev-parse HEAD
"$P" -m unittest test_shein_research_terms test_home_suggestion_bootstrap test_ranked_pool
```

## Review Focus

| 最容易出错的输入 | 要求 | 测试位置 |
|---|---|---|
| 长袖短裙，同时出现短袖联想 | 保留 long sleeve 和 mini，拒绝 short sleeve | 阶段一 test_axes |
| 人群缺失、风格缺失或裤套装 | 不猜人群，不补裸类目，保留 pants set | 阶段一 test_audience，阶段二 test_missing |
| 只有兜底或有第 4 条，旧协议仍要求三条 | 仅已核实 V5 接受 1～4 条，伪造 V5 拒绝 | 阶段三 test_plan_lengths |
| 跳组后重领、跨排序重复或回执未知 | 不错位、不重采已完成页、不重复入库 | 阶段三 test_resume，阶段四 test_attribution |
| 新词表上线后开关关闭，旧任务恢复 | V5 续原词，旧版本无改动，评分与三排序不被顺带开启 | 阶段二 test_restore，阶段五 test_rollout |

---

## 阶段一　统一输入、类别、人群和风格

**文件**　新建 `W/shein_group_features.py`、`W/tests/test_shein_group_features.py`。复用 `W/shein_research_terms.py` 的归档校验，核对 `W/handlers.py`、`W/facts_merge.py`、`W/visual_profile.py`、`W/home_suggestions.py`。创建入口在 `A/models/library.py`，启动校验在 `A/models/collection_start.py`。表单在 `A/static/src/workbench.js` 和 `A/static/src/workbench.xml`。更新 `A/tests/test_collection_start.py`。

**接口**　新增纯函数 `normalize_group_features(*, snapshot: dict, profile: dict, facts: dict, keywords: dict) -> dict`。输入为已校验、同快照的归档载荷。输出为 category、components、audience、style、core、features、evidence、warnings。每个特征含 code、axis、phrase、source_ids、weight，缺失值使用 None，禁止依赖集合迭代顺序。

- [ ] 1.1 从 `W/tests/fixtures/shein_shirt_dress.json` 派生只读夹具，原夹具为短袖长裙，长袖短裙用例需同步替换事实、画像和关键词，不得混用矛盾证据。补女装、童装、裤套装和缺失信息。实现 test_axes、test_audience、test_unknown_style、test_conflicting_category。先跑 `"$P" -m unittest test_shein_group_features`，预期新模块尚不存在。核心断言如下。

```python
self.assertEqual((pants["category"], pants["audience"]), ("pants set", "women"))
self.assertIsNone(image_only["audience"])
self.assertIsNone(scene_only["style"])
self.assertTrue({"long_sleeve", "mini_length"} <= {f["code"] for f in dress["features"]})
self.assertNotIn("short_sleeve", {f["code"] for f in dress["features"]})
```

- [ ] 1.2 增加受控类别映射。womens_pants_set、womens_skirt_set、womens_shorts_set、womens_suit 分别映射 pants set、skirt set、shorts set、suit，人群 women。formal_gown 映射 formal gown。其余从 CATEGORY_CODES 的明确英文类别取值，未知类别暂停。核对件数组合，禁止把 shirt dress 拆成 shirt 和 dress 两件。
- [ ] 1.3 人群只接受 women、men、girls、boys、baby。依次读取用户创建时指定的人群、明确带人群的品类和有证据的商品属性。不同明确来源冲突时提示核对，不允许覆盖矛盾。多个人群或缺失记 unknown，不由模特、背景、裙子或英文联想推定。创建 SHEIN 表单增加可空下拉框，写入快照顶层 `search_audience`，为空时省略。校验创建请求幂等摘要覆盖此字段，不改旧 collection_config 的精确键集合。禁止从启动 RPC 覆盖快照。核对所有独立采集快照创建入口，包括导入与手工创建。对符合范围的新快照由服务端统一写入顶层 search_group_schema=5，与快照一同计算摘要。拒绝客户端传入此标记。历史快照不补写。
- [ ] 1.4 风格只取画像 style_codes 中有独立商品风格证据支持的第一项。首版白名单为 casual、elegant、boho、party、sporty、vintage、sexy、minimalist、streetwear。没有可靠证据则为空，不能把画像必填默认值当证据。童装和 baby 排除 sexy。记录被省略原因。保持旧 STYLES、query_seeds 和视觉证据字段约束。
- [ ] 1.5 为 V5 独立建立同义词和互斥轴。long sleeve 与 long sleeves 归一，button-front 与 button front 归一。先取结构子类如 shirt dress，再取 lace、striped、floral 等纹理图案，最后取可核实的明显剪裁。相同优先级先双源，再按 code 排序。次要特征权重建议为门襟、裙长或裤长、裤型 5，袖长 4，领型、轮廓 3，腰带、开衩、褶皱 2。保留未入词证据，禁用未定义轴。复核历史 long_sleeve、mini_length 与 V4 误判的回放差异。
- [ ] 1.6 复跑 `"$P" -m unittest test_shein_group_features test_shein_research_terms test_visual_profile_local test_home_suggestions`，全部通过。用阶段四隔离库命令执行创建用例，确认旧表单兼容、越权与非法枚举被拒绝。提交建议为 `feat: normalize evidenced SHEIN search attributes`。

## 阶段二　组合、评分、去重与封存

**文件**　新建 `W/shein_four_groups.py`、`W/tests/test_shein_four_groups.py`。修改 `W/home_suggestion_bootstrap.py`、`W/research_launchd.py`、`W/tests/test_home_suggestion_bootstrap.py`、`W/tests/test_research_launchd.py`。复用 `W/shein_research_terms.py` 的来源校验，不改变旧 dress_queries。

**接口**　新增 `build_groups(features: dict, suggestions: list[str] | None) -> list[dict]`、`validate_v5_selection(selection: dict, record: dict, claim: dict) -> None`。四个固定槽位存 group、text、score、reason、query_index、evidence_ids。未生成槽位的 text、score、query_index 均为空。实际索引从 0 开始连续编号。执行进度另存，不修改封存摘要。

- [ ] 2.1 写 test_shirt_dress、test_lace、test_pants_set、test_missing、test_no_valid_term、test_synonyms、test_ties、test_restore。先跑 `"$P" -m unittest test_shein_four_groups`，预期缺少构造函数。夹具用空联想和相同证据等级。下例的衬衫裙次要特征仅有长袖和前排扣。

```python
rows = build_groups(shirt, [])
self.assertEqual([r["text"] for r in rows], [
    "long sleeve button front shirt dress", "button front shirt dress",
    "dress women casual", "dress women",
])
rows = build_groups(dict(shirt, style=None), None)
self.assertEqual([r["query_index"] for r in rows], [0, 1, None, 2])
self.assertEqual(rows[3]["text"], "dress women")
self.assertIsNone(rows[3]["score"])
```

- [ ] 2.2 每个轴至多一个值，按权重、证据等级和 code 取前六个次要特征。枚举 2～3 个特征的合法精准组合，最多 35 个。采用受控英文短语模板，先袖长，再门襟、腰部、裤型、纹理或图案、长度、结构子类、类别，其余轴在结构子类前按 code 升序放置。禁止把复合词拆开。按设计稿五项评分，取最优五个留作审计。相似款只从胜出精准词的次要特征中任选一个，若无精准词则从可用特征中选一个。同一 core 不能重复占位。
- [ ] 2.3 使用精确分数比较，显示保留两位。覆盖分母按同一商品可用特征的前 3 项或前 1 项权重求和，零分母跳过该组。联想只使用通过校验的真实返回。例测全部双源、覆盖满分、自然模板、六词以内时，联想不可用为 100，联想成功但无匹配为 75，完全匹配为 100。打乱输入多次，输出与摘要一致。
- [ ] 2.4 扩展严格拼接 [category, audience, style]，兜底严格拼接 [category, audience]。按设计稿语义键和文本双重去重。缺项记录 missing_core、insufficient_features、missing_audience、missing_style、duplicate 或 unsupported。没有可执行组时返回明确的等待原因，不写空计划，不降回旧版搜索。
- [ ] 2.5 在 seal_suggestion_plan 中先恢复既有封存，再按新开关决定首次生成。正式研究服务明确设置 `SHEIN_FOUR_GROUP_SNAPSHOTS=all`，仅对符合全局范围且带服务端 search_group_schema=5 标记的新快照优先使用 V5。off、未配置或非法值关闭首次生成，非法值告警。同步更新 plist_bytes 和 service_environment，确保 scoped 进程透传开关。V5 的 queries 和 search_tiers 使用同一完整有序的可执行行列表，每行仍仅有 text、source，组元数据另存 groups。source 沿用现有枚举，原样命中联想用 platform_suggestion，类别兜底用 category_anchor，其余组合用 image_fallback，另在组证据中标明人工输入来源。
- [ ] 2.6 封存 search_term_version=5、规则修订号、四组映射、输入和联想摘要、归档 ID、来源快照、候选及评分分解。校验公司、任务、快照、原图、归档摘要、合法词序与组映射。available_expansion 对 V5 返回空列表。restore_home_suggestions 从同版本规则及原始证据复核，禁止重查联想或重选词。篡改任一组、输入或证据必须被拒绝。
- [ ] 2.7 执行 `"$P" -m unittest test_shein_four_groups test_home_suggestion_bootstrap test_research_launchd test_shein_research_terms`，全部通过。确认未配置时关闭，正式环境显式 all 时新快照命中，旧样例摘要不变。提交建议为 `feat: seal up to four deterministic SHEIN queries`。

## 阶段三　让采集、早停和续跑共用一份词表

**接口**　在 `W/shein_four_groups.py` 增加 `verified_queries(record: dict, claim: dict) -> tuple[str, ...]`，仅校验 V5，返回已封存文本。对内由已校验计划传递 n 和组映射，外部请求无权自行声明 n 或开启 V5。

| 路径 | 文件，均相对 W | 检查与改动 |
|---|---|---|
| 封存回传与绑定 | research_bridge_protocol.py、research_return_bridge.py、collector_cli.py、interactive_dispatcher.py | 入口做类型和长度初检，绑定时逐项核对已封存文本，删除 V5 提示中必须返回三词的要求 |
| 首页推进 | direct_search.py、tiered_search.py、term_search.py、card_only.py、card_sales_v3_pipeline.py、collector_progress.py | 按实际 n 初始化、推进和结束，不再取前三条或追加词 |
| 页面证据 | tab_receipt_factory.py、tab_receipt_store.py、tab_receipt_broker.py | 查询下标必须小于 n，核对文本和排序，禁止扩展分支把第 4 条再次追加 |
| 收尾与恢复 | prepared_search_recovery.py、archived_recovery.py、research_service.py、visual_v3_finalize.py、collector_import.py | 校验已完成前缀、实际页数与封存词，保留未知回执和已确认操作 |
| 评分 | ranked_pool.py、ranked_rounds.py | 仅给通过 V5 校验的计划增加版本资格，保持其余原有条件，按有效组数计轮次 |

- [ ] 3.1 新建 `W/tests/test_shein_group_execution.py`，覆盖 test_plan_lengths、test_no_append、test_resume、test_old_plan、test_rank_gate。先执行 `"$P" -m unittest test_shein_group_execution`，预期 1、2、4 条被旧校验拒绝。以下为夹具断言，bind、sealed、resume 为该测试模块内调用真实绑定和恢复入口的帮助函数。

```python
for n in (1, 2, 3, 4):
    record, claim = sealed(n)
    expected = verified_queries(record, claim)
    self.assertEqual(len(expected), n)
    self.assertEqual(bind(record, claim, list(expected))["queries"], list(expected))
    with self.assertRaises(ValueError):
        bind(record, claim, [*expected, "dress"])
self.assertEqual(resume(completed=["exact", "similar"], skipped=["expand"]), (2, "dress women"))
```

- [ ] 3.2 对照上表审计所有固定长度校验。协议解析层只为 SHEIN 首页容许 1～4 条传入，服务端在任何写入或浏览器动作前校验版本和完整有序文本。缺少 V5 封存时仍要求旧三条。绑定摘要覆盖版本、组映射摘要、原图、公司和任务。V5 的 queries 一次声明完整列表，数据库 query_index 连续，不能用页面已执行数替代计划长度。
- [ ] 3.3 逐一验证 direct 与回执路径。禁用 V5 追加查询指令并检查 next_round 不再申请扩展。对只经过旧协议的 collector_staged_policy.py、visual_v2_policy.py、visual_v2_finalize.py 保留原行为，增加隔离回归用例。扫描仍含固定长度的分支，逐个说明可达性。

```bash
rg -n 'len\(.*(queries|tiers|completed_pages).*([369])|queries\[:3\]|queries\[3:|initial_query_count|search_term_version' "$W" "$A/models" -g '*.py' -g '!test*'
```

- [ ] 3.4 按公司、快照、任务、计划摘要、租约、查询序号和排序核对回执。换租约时复用已核实的证据，旧租约迟到写入必须拒绝。模拟第 2 词第 2 排序后断线、跳过扩展、图库导入回执丢失三种中断。恢复时仅继续未确认部分，未知导入先对账，不能重开新任务。
- [ ] 3.5 单排序和三排序分别验收，最多 4 与 12 个有效首页。满 K 且最低视觉分达到 90 时允许提前停止。连续两完整词无改善只在满 K 时停止。半途失败不算无改善。未评分任务保持原行为，套装不得进入单件连衣裙评分。对比开启前后的页面请求记录，确认 Chrome 收到相同格式的单条搜索指令。
- [ ] 3.6 运行下列回归，预期全部通过。提交建议为 `feat: execute and resume verified variable-length SHEIN plans`。

```bash
"$P" -m unittest test_shein_group_execution test_research_bridge_protocol test_research_return_bridge test_direct_search test_direct_search_recovery test_card_only test_card_sales_v3_pipeline test_collector_progress test_tab_receipt_factory test_tab_receipt_store test_tab_receipt_broker test_archived_recovery test_ranked_pool test_ranked_rounds test_ranked_sort_recovery
node --test "$W/tests/shein_direct_search.test.cjs" "$W/tests/collector_progress.test.cjs"
```

## 阶段四　工作台、进度校验与分组收益

**文件**　修改 `W/search_term_metrics.py`、`W/research_return_bridge.py`、`W/research_service.py`、`A/models/library.py`、`A/models/workbench.py`、`A/static/src/workbench_helpers.js`、`A/static/src/workbench.js`、`A/static/src/workbench.xml`。新建 `W/tests/test_shein_group_metrics.py`、`W/tests/shein_group_workbench.test.cjs`、`A/tests/test_shein_groups.py`，在 `A/tests/__init__.py` 注册。

**接口**　新增 `group_progress(selection: dict, ledger: dict) -> list[dict]`。内部 ledger 由已验证的页面、商品、视觉和图库回执构成。进度中保留原 search_terms 每条仅 text 和 source。新增可选 `search_groups_v5`，含版本、摘要和四行白名单字段。

- [ ] 4.1 写 test_attribution、test_wrong_index、test_unrun_vs_empty、test_cross_company 和前端中断恢复用例。先运行本阶段测试，预期旧校验拒绝两词进度或新字段。两组重复命中同一商品，后一组新增为 0。用夹具模拟第二次露出才首次满足评分条件。
- [ ] 4.2 V5 对 completed_pages、selected_per_query、search_terms 强制等长 n，n 为 1～4。completed_pages 仍按该词首页完成情况记 0 或 1，排序完成数另记。四行固定顺序，非空 query_index 必须覆盖 0 至 n−1，逐项匹配文本。拒绝重复组、非法计数、分数越界、来源错位和额外私有字段。仅 V5 可以使用新分支。旧协议仍校验 3～9 条。
- [ ] 4.3 去重新增按任务内平台和商品 ID 的首次出现计数。视觉通过、最终入选和成功入库按首个满足条件且被采用的有效候选来源归属。替补按实际入库记录更新，不能把已淘汰候选算入最终名单。非评分模式缺乏明细时返回 null。对已完成任务核对四组归属总数与图库成功记录一致。
- [ ] 4.4 工作台以四行展示组名、词、选词分、状态、排序数、新增、通过、入选、入库。找不到风格显示“未生成 · 缺少可靠风格”，达到目标显示“未执行 · 已提前结束”，实采无结果显示 0。保留旧版展示，仅对有权限的用户显示本公司摘要，禁止返回原始联想载荷、凭据或本地文件位置。建议按以下断言验证。

```python
self.assertEqual([r["new_items"] for r in rows], [10, 0, None, None])
self.assertEqual(rows[2]["reason"], "missing_style")
self.assertEqual(rows[3]["status"], "not_run")
self.assertEqual(sum(r["imported"] or 0 for r in rows), len(successful_product_ids))
```

- [ ] 4.5 运行下列测试。Odoo 使用本机一次性测试库，提前确认 PostgreSQL、模块依赖和端口可用。每次运行创建新库，创建失败立即停止，禁止指向正式库。检查测试日志中的用例数和失败数，禁止把未加载测试视作通过。提交建议为 `feat: report SHEIN query groups and verified outcomes`。

```bash
"$P" -m unittest test_shein_group_metrics test_research_service test_ranked_gallery
node --test "$W/tests/shein_group_workbench.test.cjs" "$W/tests/shein_ranked_workbench.test.cjs"
(
  set -e
  db="test_shein_groups_$(date +%Y%m%d%H%M%S)_$$"
  createdb "$db"
  "$P" odoo-bin -d "$db" -i meli_optimization --addons-path=addons,deploy/mercado/addons,.local/addons \
    --test-enable --test-tags /meli_optimization --stop-after-init --http-port=18069 --max-cron-threads=0
)
```

## 阶段五　离线回放、正式部署、V5 实测和回滚

**文件**　新建 `S/replay_shein_four_groups.py`、`W/tests/test_shein_group_rollout.py`，更新 `S/report_home_search_terms.py`、`S/report_ranked_dresses.py`。参照 `S/replay_ranked_dresses.py` 中的离线处理方式。输出仅包含脱敏夹具 ID、组词、分项、跳过原因和汇总指标。

- [ ] 5.1 实现 test_rollout 和 test_replay_without_network。覆盖新快照直接启用、无标记旧快照首次领取、伪造标记、all、off、非法值、关闭后重领，以及 V4 与 V5 开关同时命中。先跑 `"$P" -m unittest test_shein_group_rollout`，预期缺少回放入口。实现新脚本参数 `--fixtures`、`--output` 和 `--offline`，离线模式强制禁用外部请求及业务写入。
- [ ] 5.2 用夹具覆盖设计稿全部例子、明确人群冲突、女童、无联想、空联想、同义词和重复商品。补充 #847 脱敏输入做两次回放，原样记录未知人群，再用独立夹具补充 women 验证四组。旧页面没有采过的新词只能评估词表，商品数和耗时填未知。完整回归命令如下。

```bash
report_dir="$(mktemp -d)"
"$P" "$S/replay_shein_four_groups.py" --offline --fixtures "$W/tests/fixtures" --output "$report_dir/groups.json"
"$P" -m unittest discover -s "$W/tests" -p 'test_*.py'
node --test "$W"/tests/*.test.cjs
git diff --check
git status -sb
```

- [ ] 5.3 隔离环境从新建独立采集走到图库回执，至少测试完整四组、缺风格、仅兜底、零有效词等待、第二组断线后重领、旧版任务续跑。分别观察 Odoo、Worker 和工作台中的实际词序、查询数、商品 ID 与入库数。保存版本、快照、任务 ID、开始结束时间、每组页面与去重数、早停原因。全量自动测试和隔离库测试均通过后再进入正式部署。
- [ ] 5.4 按[正式部署与回滚手册](../../../deploy/mercado/docs/shein-four-search-groups-release.md)完成分支核对、服务配置留存、任务排空、快进、模块升级和服务重启。同步更新 `W/RESEARCH_BRIDGE.md`。首次启动新研究服务即设置 all。首个新快照直接验证 V5，无需旧版对照或快照名单。旧任务兼容性由离线夹具、隔离库和只读查看历史任务验证。
- [ ] 5.5 新建一个信息完整的 V5 快照，确认四组词、实际查询顺序、提前结束原因、商品去重、回传、入库和工作台状态。后续业务自然积累至少 5 款、100 对源图与候选图时建议评估可用率、有效入库数及耗时。样本量不作为启动条件。
- [ ] 5.6 验收要求公式和词序合规率 100%，无超四词、重复入库、错归属、跨公司数据或已完成页重复执行。有相同品类、排序、批量和 K 的可比历史记录时，建议将可用率下降超过 3 个百分点、平均有效入库数低于历史的 95% 或耗时中位数增加列为复查信号。缺少历史数据则只报实测值，不补跑旧任务。
- [ ] 5.7 任一数据完整性错误立即关闭新生成开关，有效产出或耗时异常时核实原因，必要时关闭新生成开关。保留支持 V5 的读取端处理已封存任务，核实在途回执后续跑。若读取端也有缺陷，暂停受影响任务并保留证据，修复兼容读取后再恢复。禁止直接降级到无法读取 V5 的 Worker 或改写历史版本。回滚演练应证明新任务走旧策略，V5 重领仍使用相同摘要。
- [ ] 5.8 归档脱敏验收表和未通过项。提交建议为 `test: replay and compare SHEIN four-group search plans`。每阶段提交前执行 `git add -p`，新文件按本阶段清单逐个加入，例如 `git add -- "$W/shein_group_features.py" "$W/tests/test_shein_group_features.py"`，执行 `git diff --cached --check`、`git diff --cached --stat`，核对后按该阶段建议提交。合并、推送和正式切换按实施时的发布授权执行。

**验收交付物**　五阶段提交记录、离线回放报告、隔离库测试结果、实际查询与恢复证据、V5 实测耗时和质量记录、开关配置及回滚演练记录。所有等待、跳过和未实测项单列。

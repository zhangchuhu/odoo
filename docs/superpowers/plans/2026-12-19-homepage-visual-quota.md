# 首页视觉初筛（文字择优 80% + 平台排名补充 20%） Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**目标**　 采完当前词的完整首页后，SHEIN 按 Most Popular、Top Rated 各选最多 10 件，美客多按默认排序选最多 20 件。各排序先按标题匹配分选 80%，再从剩余商品按平台展示顺序补 20%。评完本词全体入围商品，先录取常规合格商品。所有有效词用完仍不足 K，就将各轮通过硬性校验的剩余商品按视觉分降序递补至 K。

**架构**　 Odoo 在新快照中写入配额和文字规则版本。Worker 复用完整首页和任务级记录，在创建视觉队列前确定入围名单。Worker 和 Odoo 共用纯函数，后端根据封存证据复算名单、排名及实际入库顺序。

**技术栈**　 Odoo 19、Python、PostgreSQL、SQLite、OWL、Node、macOS launchd。无需新增外部服务。

**依据**　 [普通爆款研究首页评分设计](../specs/2026-12-19-homepage-visual-selection.md) 与[原执行计划](2026-12-19-homepage-visual-selection.md)。本修订以两站 V5 为基础，替换原设计中的全量评分和此前纯文字取前 N 的方案。以下均为待批准的实施步骤，尚未上线。

## 运营规则与验收示例

| 平台及页面 | 文字优先名额 | 页面顺序补充 | 本页上限 |
|---|---:|---:|---:|
| SHEIN Most Popular | 8 | 2 | 10 |
| SHEIN Top Rated | 8 | 2 | 10 |
| 美客多 México 默认 | 16 | 4 | 20 |

80% 和 20% 指满额时的件数分配，不是混合分数。第一个环节选完后，从页面开头扫描剩余合格商品，不随机抽取。两个环节都不得越过销量、广告及证据校验。自然排名指当次页面内合格商品的先后顺序，不使用视觉录取名次。

**手工复算**　某个热门页有 12 件合格商品，按页面顺序编号 1–12。按文字分降序前十是 5、6、7、8、9、10、11、12、4、3。先选 5–12，再补 1、2。3、4 本页未选，可在高分页或下一词重新竞争。按页面顺序送评 1、2、5–12。若 1 号视觉最相似，可直接获得本轮第一个入库名额。

**不足名额**　分配按固定上限执行。热门页合格 9 件就取 8+1，合格 6 件取 6+0，高分页仍最多 10 件。标题均无有效特征时按页面顺序取满可用名额，并单列文字零分件数。短标题不扣分，但匹配机会会减少，预留排名名额用于降低漏选风险。

### 最终入库规则（用户已选定）

**目标是取得 K 件真实入库回执。** 75 分是常规录取优先线。当前词未录满，先继续后面的有效词，优先找更相似的商品。只有全部有效词都已经完成评分、常规候补耗尽且无未决写入，才从本任务所有轮次中选取低于 75 分且通过硬性校验的剩余商品。按视觉分从高到低补齐全部缺额，不设额外分数下限。保留真实分数及“择优递补”标记。V5 的兜底搜索是最后一组搜索词，择优递补直接使用已评分商品，不新增搜索和视觉名额。

| 场景（K=3） | 预期结果 |
|---|---|
| 全部通过硬性校验，跨词评分 68、74、59、71 | 依次录入 74、71、68，共 3 件 |
| 已入库 1 件。余下 74、72、67。74 的完整图库确认失败 | 尝试 74 后顺延 72、67，累计 3 件 |
| 第一个词 74、72，第二个词 91、87、81 | 先搜第二词，录满 91、87、81，不启用低分递补 |
| 92 分有品类冲突，80 分缺证据，只有 63 分可用 | 仅录入 63，部分完成并报告还差 2 件 |
| 全部硬拒、无可用图或图库全部失败 | 保留原任务，显示具体原因并等待处理，禁止报成功 |

## Global Constraints

- 只对新快照、普通独立爆款研究 `research.bestseller` 生效，沿用 `card-only-v1`、`continuous-v1`、`full_homepage=true`、`homepage_rounds=true` 以及已启用品类。未纳入的品类走原流程。保持旧快照、旧试点、链接采集、公司图库、Temu 和生图流程不变。
- SHEIN 只采 Most Popular 和 Top Rated 首页，按此顺序执行。两页均为 `home_complete` 且证据通过后才选择候选。美客多只采当前词默认排序的完整首页。真实空页允许结算，残页、排序不符、加载未完成时保留进度，禁止冒充空页。
- SHEIN US 和美客多墨西哥站的新快照均按 V5 精准、相似、扩展、兜底顺序执行最多 4 词，每平台单任务最多 80 件。信息不足允许少于 4 词。先合入美客多四组搜索改动，原有 3–9 词的美客多快照不应用新配额。录满即停。单件重试不占新名额，调用次数与不同商品数分开统计。
- 销量沿用 `min_sold`，不新增星级或评价门槛。K 沿用 `result_limit`，代表全任务目标入库件数。常规录取 V ≥ 75，最终择优递补允许 V < 75。两类均须满足原图适用权重 ≥ 70、可核对比例 ≥ 80%、品类结构匹配及全部原有硬条件。计分沿用原有整数精度。
- 保持每批 1 件，五件模式仅做隔离兼容测试。沿用 25 分钟停止派发新搜索或评分、30 分钟停止派发新图库操作的时间预算。手动恢复按原协议追加窗口。满 20 件不会缩短采集首页的时间。
- #862 已取消，禁止恢复、重跑或拿它继续测评。暂不测试或开放单件上衣、单件下装的真实任务。不备份 PostgreSQL 或 SQLite，不创建旧策略对照任务。本文件仅供审核，视觉配额的实施和上线在批准后执行。

## Review Focus

1. 同一商品在多个分片、排序和词中出现，只有实际入围才占名额。见任务 1、2。
2. 标题缺字段、西语重音、复合品类和否定词不应误杀相似款。标题很短的榜首能通过预留名额入围。见任务 1。
3. 一个排序不足 10 件，另一个排序有上百件，仍不借位。真实空页和断线残页分别处理。见任务 2。
4. K=1、跨租约、图片失败或最后一件胜出，不能提前录取、追加第 21 件或改变名单。见任务 2、3。
5. 服务端能发现总数正确但 8+2 变为 10+0、跨排序挪用名额、漏项、重复和篡改。旧快照仍按旧口径展示。见任务 3、4。

---

## 代码起点与准备

编写时开发工作树 `codex/shein-keyword-research` 与运行目录本地 `19.0` 均在 `0900c12b3`，两站 V5 已合入。以下路径和命令从开发工作树根目录开始，实施前重新核实分支、工作树及依赖。

```bash
export W=deploy/mercado/optimization_worker
export A=deploy/mercado/addons/meli_optimization
export D=deploy/mercado/docs
export R=/Users/hugo_1/Workspace/PythonProject/odoo
export PYTHONPATH="$PWD/deploy/mercado:$PWD/$W/tests${PYTHONPATH:+:$PYTHONPATH}"
export PY="$PWD/.venv/bin/python"
git status --short --branch
git -C "$R" status --short --branch
git log --oneline 19.0..HEAD
git merge-base --is-ancestor 19.0 HEAD
```

各任务的 UT 命令统一用 `"$PY" -m unittest -v` 加模块名。先运行新增测试，确认指定断言失败，再实施并复跑，要求输出 `OK`。逐任务只暂存列明的改动，运行 `git diff --cached --check` 后提交。

## 第一阶段　确定入围规则

### 任务 1　确定文字相关性和名额

**文件**　新增 `$A/domain/homepage_shortlist.py`、`$W/tests/test_homepage_shortlist.py`。修改 `$A/domain/homepage_selection.py`、`$A/models/library.py`、`$W/homepage_policy.py`、`$W/tests/test_homepage_policy.py`。沿用 `homepage_profiles.py` 和 `visual_ranking.py` 的标准特征值。

**接口**　新增 `quota(platform: str) -> dict`、`text_score(profile: str, source: dict, title: str) -> tuple[int, list[str]]`、`select(policy: dict, exposures: list[dict], prior_ids: set[str]) -> dict`。通过 `homepage_selection` 相对导入该纯函数模块，Worker 从现有 `domain.homepage_selection` 使用同一实现。输出 `selected` 坐标列表、逐曝光 `audit`、入围来源 `picks` 和按排序汇总的 `counts`。坐标统一为 `(sort_code, batch_index, position)`，使用当前词内的原始位置。

- [ ] 新增以下测试，运行 UT `test_homepage_shortlist test_homepage_policy`，先确认现有流程没有限额或文字选择能力。

```python
# test_limits_and_overlap，同分，编号表示页面顺序
self.assertEqual(pick(popular=ids(1, 15), rated=ids(6, 25)), [*ids(1, 10), *ids(11, 20)])
self.assertEqual(pick(popular=ids(1, 6), rated=ids(7, 50)), ids(1, 16))
self.assertEqual(pick(popular=[], rated=ids(1, 50)), ids(1, 10))
self.assertEqual(pick(default=ids(1, 120)), ids(1, 20))
# test_normalized_titles，原图为翻领、长款、短袖、蕾丝单件连衣裙
self.assertEqual(points("Vestido largo de encaje, manga corta, cuello camisero"), 75)
self.assertEqual(points("Dress"), 30)
self.assertEqual(points("Dresser"), 0)
self.assertEqual(points(""), 0)

# test_reserved_positions，输入依次为页面各商品的文字分，返回各通道选出的页内序号
self.assertEqual(channels([0, 0, 30, 40] + [75]*8, limit=10),
                 (ids(5, 12), ids(1, 2)))
self.assertEqual(channels([0]*4 + [30]*4 + [75]*16, limit=20),
                 (ids(9, 24), ids(1, 4)))
self.assertEqual(channels([0]*13, limit=10), (ids(1, 8), ids(9, 10)))
self.assertEqual(channels([30]*9, limit=10), (ids(1, 8), ["9"]))
```

测试辅助函数 `channels` 按给定分值构造合法标题与源特征，调用真实选择器后按来源取 ID。测试辅助函数 `ids(a,b)` 生成两端都包含的字符串 ID。测试 `pick` 将传入各排序的 ID 转成合格曝光，再调用 `select`，按排序及页内位置返回入围 ID。`points` 返回 `text_score` 的第一项。

- [ ] 在 `homepage_selection.settings` 中通过 `get("shortlist") == "title-rank-v1"` 为开启限额的新快照增加 `shortlist={version: "title-rank-v1", per_term: 20, by_sort: {popular: {text: 8, page: 2}, rated: {text: 8, page: 2}}}`。美客多使用 `by_sort: {default: {text: 16, page: 4}}`。只接受与平台完全匹配的固定配置，拒绝未知版本、缺项、布尔值和非整数。在 `$A/models/library.py` 创建快照时，要求 `search_group_schema == 5` 且 `card_only_acceptance=False` 才写入该字段。Worker 新建配额策略时强制核实已封存 V5 查询和对应平台，禁止降级成旧的 3–9 词策略。同一批次新快照同时写入 `admission="fill-to-k-v1"`，与 `shortlist` 一同封存。两个标记缺一或版本不匹配时拒绝执行。旧快照无这两个字段时完整保留旧逻辑。把该字段纳入原策略摘要、恢复及结果清单。
- [ ] 文字预筛只用商品卡已有标题和原图已确认的标准特征。用 Unicode NFKD、去重音、小写、标点转空格及整词匹配。较长词组优先，限定英文和墨西哥西语别名。每项最多记一次，未知、不适用、缺失、互相矛盾时对应维度记 0，其他维度照常计分。仅使用源特征中 `status=known` 的值。按固定分值相加，不因缺字段缩小分母。文字得分没有淘汰线，不调用额外模型，不进商品详情。

| 文字匹配维度 | 分值 | 取值依据与首版示例 |
|---|---:|---|
| 品类 | 30 | 单件裙 `dress/dresses/vestido/vestidos`，套装 `set/conjunto/2 piece/dos piezas`。先识别整组词，`skirt set` 不作为单件裙 |
| 结构 | 20 | 单件裙的廓形，如 `a-line/línea A`。套装要求上、下装类型同时匹配，如 `blouse + pants/blusa + pantalón` |
| 长度 | 15 | 单件裙用 length，套装用 pants_length 或 skirt_length。例 `maxi/long dress/vestido largo`、`midi` |
| 领型 | 10 | `shirt collar/collared/cuello camisero`、`v neck/escote en V` |
| 袖长 | 10 | `short sleeve/manga corta`、`sleeveless/sin mangas`。先消化袖长词组，避免把 long sleeve 识别为长裙 |
| 材质或纹理 | 10 | `lace/encaje`、`satin/satén`、`knit/tejido de punto` |
| 风格 | 5 | `elegant/elegante`、`casual`、`boho` 等明确风格词 |

- [ ] 建立版本化别名表，覆盖上述例词、裤装、短裤套装和裙装套装。加入 `test_negation_and_ambiguity`，断言 `sin encaje` 不加蕾丝分，`sin mangas` 只匹配无袖，`long sleeve mini dress` 不匹配长裙。无字典或标题被截断时保留可证实的匹配，其余按原位置排。颜色、销量、价格、评论和促销词不增加文字分。
- [ ] 实现确定性的双通道选取。使用封存的 `policy["sorts"]` 顺序，按 `(batch_index, position, product_id)` 遍历同排序，保留同 ID 首个有效曝光。先排除本任务之前词和本词前一排序已入围的 ID。按下列顺序分配名额。本页落选商品在后续排序或搜索词出现时可以重新竞争。

```python
by_channel = {}
blocked = set(prior_ids)
for code in policy["sorts"]:
    cap = policy["shortlist"]["by_sort"][code]
    pool = [row for row in first_valid_by_sort[code] if row.pid not in blocked]
    text = sorted(pool, key=lambda r: (-r.points, r.batch, r.pos, r.pid))[:cap["text"]]
    chosen = {r.pid for r in text}
    page = [r for r in pool if r.pid not in chosen][:cap["page"]]
    by_channel[code] = (text, page)
    blocked.update(chosen)
    blocked.update(r.pid for r in page)
```

- [ ] 每轮记录 `picks`，每项为 `[pid, sort_code, batch_index, position, channel, points, matched_fields]`。通道为 `text` 或 `page`。保留原始坐标排序的 `selected` 和 `expected`，禁止用文字排名重排视觉同分次序。每排序的唯一可选件数为 M，文字件数等于 min(M, 文字上限)，补充件数等于 min(M − 文字件数, 补充上限)。保留零分标记，不能把零分入围等同于命中特征。
- [ ] 补充 `test_short_title_can_win`、`test_same_card_in_both_channels`、`test_unselected_can_return` 和 `test_no_extra_io`。断言首位短标题可获补充名额，文字已选的榜首跳过后继续顺延，上页落选者可在下页入选，同排序多分片重复仅占一席。网络、模型、图片及详情请求计数在初筛阶段均为 0。
- [ ] 运行 UT 并提交 `feat: define versioned homepage text shortlist and per-sort limits`。


## 第二阶段　完整首页采集与视觉入队

### 任务 2　只让入围商品进入评分队列

**文件**　修改 `$W/homepage_pool.py`、`$W/ranked_pool.py`、`$W/interactive_dispatcher.py`、`$W/RESEARCH_BRIDGE.md`。测试 `$W/tests/test_homepage_flow.py`、`test_homepage_pool.py`、`test_mercado_homepage_selection.py`、`test_ranked_sort_recovery.py`。

**接口**　保持 `seal_page(db, scope, state, config, fence)` 和 `next_page_step(db, scope, state, terms, config, fence)` 的签名。沿用 `ranked_exposures` 存全部曝光，`ranked_items` 存需要评分的商品，`ranked_state` 存本词冻结名单。

- [ ] 在现有 SQLite 和桥接测试里构造完整两页，加入 `test_20_of_161`、`test_below_quota_first_page`、`test_cross_term_skip`、`test_mx_selects_twenty`。使用合成商品卡和已有 JPEG 测试夹具，禁止连接正式任务。运行 UT `test_homepage_flow test_homepage_pool test_mercado_homepage_selection test_ranked_sort_recovery`，确认超额入队的失败。

```python
self.assertEqual(after_popular["stage"], "search")
self.assertEqual(after_popular["sort_code"], "rated")
self.assertEqual(visual_calls_before_rated, 0)
self.assertEqual(len(state["audit"]), 161)  # 该用例为 161 个不同的合格曝光
self.assertEqual(len(state["expected"]), 20)
self.assertEqual(len(set(state["expected"])), 20)
self.assertEqual(selected_by_sort, {"popular": 10, "rated": 10})
self.assertEqual(set(next_term_ids) & set(previous_selected_ids), set())
self.assertEqual(len(mx_selected_ids), 20)
self.assertEqual(channels_by_sort, {"popular": (8, 2), "rated": (8, 2)})
self.assertEqual(mx_channels, {"default": (16, 4)})
```

- [ ] 在 `seal_page` 保持首页、页尾、截图、查询词、分片和排序证明校验。在所有页完成后复用 `known_ids`、`evidence`、销量冲突判断和美客多 `valid_item`。明确要求 `is_ad is False`，不接受销量未知、低于门槛、证据缺失、缩略图 URL 不合法、跨排序销量冲突或平台身份无效的卡片。用 `test_filter_before_limit` 验证前 10 件均为广告时后续合格者仍有机会。
- [ ] 两遍处理曝光。第一遍确定基础资格并调用任务 1 的 `select`。第二遍按原位置调用 `ranked_pool.record_exposure` 写入证据，仅被选中的坐标可设置 `usable=True`。基础资格单独存 `base_usable`，避免把配额排除误记为原始证据无效。其他曝光保留明确原因，包括 `ad`、`duplicate`、`quota_excluded` 和现有过滤原因。禁止将超额商品写入 `ranked_items` 后再裁切，否则会污染后续词的去重集合。
- [ ] 保持任务内已评、待复核、图片最终不可用和已入库商品不再入围。只因配额未入围或先前证据不足的商品可在后续有效曝光重新竞争。选中后身份与原排序、标题、商品卡、截图绑定，禁止跨曝光拼接。
- [ ] 在同一受租约保护的 SQLite 事务保存 `expected`、`pages`、`audit`、`picks`、`shortlist_counts` 和入围摘要。将新增字段同步写入 `next_page_step` 的轮次历史和 `decorate_result` 的清单，随策略一并计算摘要并校验。重复包和恢复均使用冻结名单。只有已确认过期且未提交的当前词可重采。在切换词和 `retire_expired` 过期重采时清理本词名单及计数，保留此前确认记录。
- [ ] 视觉投递只读 `expected`。入围前过滤掉的卡片由同排序后续候选补位。入围后缩略图加载失败按原机制重试一次，仍不可用则记终态，不追加新人。无效模型回执按原协议补同一件，未达终态不结算。更新宿主说明，禁止额外人工选样、抢先评分、补采 Recommend 或翻页。
- [ ] 保留旧用例 `test_last_of_120_wins`。新用例增加“第 120 件文字最匹配可入围”和“首个排序仅 6 件、第二个 10 件时分母为 16”。补测热门页前两件文字分最低且已获页面补充，高分页重复出现这两件后仍从余下商品取 8+2。运行 UT 并提交 `feat: seal only shortlisted cards after complete search pages`。

## 第三阶段　服务端复算、续跑和录取

### 任务 3　校验每个名额并按视觉相似度录取

**文件**　修改 `$W/homepage_pool.py`、`$W/homepage_gallery.py`、`$W/ranked_rounds.py`、`$W/visual_v3_finalize.py`、`$A/domain/homepage_selection.py`、`$A/models/library.py`。测试 `$W/tests/test_homepage_selection.py`、`test_homepage_handoff.py`、`test_homepage_flow.py`、`$A/tests/test_homepage_selection_odoo.py`、`test_collection_start.py`。

**接口**　沿用 `valid_manifest(manifest, company, task, snapshot, k)`、`check_proof(manifest, proof)`、`_check_ranked_manifest` 和 `_expanded_homepage_result`。为带 `shortlist` 的新清单增加独立的 `validate_shortlist(manifest: dict, proof: list) -> bool`，按原始坐标复算。

- [ ] 先增加 `test_reject_quota_tamper`、`test_last_shortlisted_wins`、`test_budget_resume_same_ids`、`test_unavailable_no_twenty_first`。运行 UT `test_homepage_selection test_homepage_handoff test_homepage_flow test_visual_batch test_ranked_gallery test_shein_round_recovery test_candidate_image_upload test_research_return_bridge`。

```python
self.assertFalse(check(forged_counts={"popular": 11, "rated": 9}))
self.assertFalse(check(replace_top_title=True, rehash_manifest=True))
self.assertFalse(check(replace_page_picks_with_text=True))
self.assertFalse(check(swap_channels_only=True))
self.assertFalse(check(remove_shortlist=True))
self.assertEqual(resumed["expected"], initial["expected"])
self.assertEqual(imports_after_19, [])
self.assertEqual(imports_after_20, [best_visual_id])
self.assertLessEqual(len(distinct_requested_ids), 20)
```

- [ ] 保留现有 `proof_version=2` 的附件与紧凑引用协议。用快照的 `shortlist.version=title-rank-v1` 区分新旧分支。校验快照、清单与证据的策略完全一致，禁止缺失、降级、替换。旧版 `check_proof` 的 `seen` 只记录曾经入围的 ID，新版按完整页重放同排序重复、跨排序入围和跨词入围三种情况。旧版三元组和排除原因保持兼容。
- [ ] `archive_pages` 从原始读取记录按坐标重建标题及基础证据。每张曝光带商品 ID、原始标题、是否广告、销量原文、基础证据校验状态、原排序位置、文字命中字段及分数、入围或排除原因。重复标题可按摘要去重存储。读取时核对卡片原始字段及坐标，不能只比 ID 和截图摘要。在 `_expanded_homepage_result`、失败登记与逐件入库校验入口共用校验器。服务端以快照限额和封存源特征复算两步名单，不信任 Worker 的文字分或入围标签。逐条比对 `audit`、`picks`、`expected`、计数、视觉结论和排名。检查证据与已有截图、原始卡片、任务、公司、快照绑定。空名单也须有完整证据。
- [ ] 沿用已登记的 JSON 证据附件和紧凑结果引用。覆盖双平台四词多分片、美客多旧九词快照兼容、超长标题和超过 256 KiB 的证据测试。若接近单份 5 MiB 限额，按词使用已登记的轮次附件并引用前轮摘要，禁止截断曝光或上调全局限制。旧版结果按快照对应校验器回放。
- [ ] 只有本轮入围的所有 ID 都有终态，才将本轮通过硬性校验且 V ≥ 75 的商品按原始视觉匹配比例、可核对权重、销量下界、首次有效曝光、商品 ID 排序。文字分到入围为止，不加进视觉分，不分排序预留入库名额。验证 K=1 时第 20 件能胜出，K=3 时三名均来自同一排序也能录取。用同一组视觉结论交换文字分和入围通道，验证视觉排名不变。
- [ ] 保留每词一次自动提交和幂等回执。图库写入结果未知先对账，确认失败且具备有效回执才按当前词合格排名递补。只用已确认成功 ID 并集计算剩余名额。未录满且本词无合格候补才推进下一词，最后一词处理完后，按下方任务级结算规则处理。不得重新放开本词超额候选。

**跨词择优递补**

- [ ] 在 `$A/domain/homepage_selection.py` 新增 `final_reserve_ids(rows: list[dict]) -> list[str]`。从全部已评不同 ID 中只选经重算 `eligibility` 为 `record` 或 `exclude` 且仅因分数低于 75 未达常规线的条目。必须有有效图片与结论、无冲突和待复核原因、原始级别符合现有准入规则、基础资格合格。排除 `reject`、`review`、`unavailable` 及证据不完整者。以 `rank_key` 排序，主键为未舍入的视觉匹配比例，不按搜索词先后或文字分排。不得将原评分篡改成 `qualified`，不得更改历史评分规则。
- [ ] 在 `$W/homepage_pool.py`、`$W/homepage_gallery.py` 和 `$W/visual_v3_finalize.py` 保留每轮可递补商品的完整卡片和评分绑定。用已封存的实际词数判断末轮，不能硬编码第 4 词，超时、暂停、残页都不能触发提前递补。非末轮仅保留常规 `order`。末轮即使是空页也要在封存时将各轮常规顺序之后追加唯一的全任务递补序列，清单保存 `reserve_ids` 及入库方式。保留此前轮次和回执的原始顺序，跨租约恢复时不得丢失候补。
- [ ] 更新 `$A/domain/contracts.py`、`$A/domain/homepage_selection.py` 的 `valid_ranked_item`、`valid_manifest`、`bound_item`、`check_proof` 以及 `$A/models/library.py` 的入库和结果校验。以新快照、真实词数、各词完成证据和评分重算递补顺序。只对该策略允许分数低于 75 的可递补记录，不能靠单件声明越过校验。`valid_slot` 逐件校验前序成功或已确认失败凭据。图库不可用时顺延至真实成功数达到 K 或全部可用商品用尽。保持销量门槛、完整图库校验和 `supplemental_candidates` 禁用规则。
- [ ] 在任务 3 的 Worker 和 Odoo 测试中逐一验证文首五个场景，增加 `test_last_empty_round_uses_prior_reserves`、`test_unrounded_boundary_75`、`test_forged_reserve_is_rejected`、`test_lease_resume_mid_reserve`。断言递补时不重新评分、不重放已成功 ID、不越过待对账的候选、不超过 K。用末轮前一词的高分候补与末轮低分候补验证全任务降序。

**任务级结算规则**

令 S 为本任务已确认完整图库入库的不同商品 ID 数量，K 为目标数。中间轮次允许 S=0，最后一轮无新增也不抹掉前轮成功回执。禁止把视觉合格数、候选数、已下载图片数当作 S。无未决回执时，S=K 记完成，0<S<K 且无后续可选项记部分完成。S=0 不得结为完成或部分完成。

- [ ] 在 `$W/candidate_image_upload.py` 的 `finish` 中，处理完非末轮分支后、调用 `seal_manifest` 之前，核对累计确认件数。覆盖 `$W/research_return_bridge.py` 中 `count == 0` 直接调用 `finish_round` 的路径及 `$W/research_result_candidates.py` 递补耗尽路径。在 `$A/models/library.py` 的 `_validate_card_only_result` 中以服务端事件再次确认最终结果，仅对本次新策略生效。中间空轮仍按协议提交并前进。最后一轮 S=0 时先检查未决写入，有未决先对账，有剩余可选项则继续处理。无可用商品或所有图库明确失败时保留原任务及证据，释放租约并显示具体阻塞原因和可恢复条件，禁止无限自动重试或伪造入库回执。
- [ ] 在 `$W/tests/test_candidate_image_upload.py`、`$W/tests/test_research_return_bridge.py` 和 `$A/tests/test_homepage_selection_odoo.py` 增加测试 `test_zero_import_cannot_complete`、`test_previous_import_survives_empty_final_term`、`test_unresolved_write_blocks_replacement`。覆盖空首页、所有图不可用、全部硬拒、图库全部失败、最后一词无合格项、回执延迟及重复回执。缺少真实成功回执时，Worker 和服务端均不能将任务记为成功。

- [ ] 测试第 9 件暂停后换租约、重复提交、旧租约迟到、图证过期、跨词保留成功项、图库首位失败及未决回执。运行上述 UT 与第五阶段 Odoo 测试，提交 `fix: verify shortlist evidence and preserve visual-only admission`。


## 第四阶段　工作台显示实际进度

### 任务 4　区分采集数、入围数、评分数和入库数

**文件**　修改 `$W/ranked_pool.py`、`$A/domain/homepage_selection.py`、`$A/models/library.py`、`$A/models/workbench.py`、`$A/static/src/workbench_helpers.js`、`$A/static/src/workbench.xml`。测试 `$W/tests/test_ranked_report.py`、`$W/tests/homepage_selection.test.cjs`、`$A/tests/test_homepage_selection_odoo.py` 和 `$A/tests/test_workbench_browser.py`。

- [ ] 先为 `rankingProgressText` 加断言。只完成第一个排序时显示“第 1 词 · 首页 1/2 · 正在采集 Top Rated”，不显示 0/0。两个排序都完成后显示“本词去重后合格 161 件 · 入围 20 件（热门 10 / 高分 10）· 文字择优 16 / 排名补充 4 · 已处理 9/20”。单边不足时显示 6、10、16。美客多展示“默认排序 20”，不用 SHEIN 排序名。零入围显示“无符合条件的候选”，标明下一词或后续处理步骤。评分未完成且尚无成功回执时显示“待评分完成后入库 · 目标 K 件”，有在途写入时显示“等待入库回执”。已有确认入库的前轮商品要持续显示实际数量。旧快照仍可显示 114/120。
- [ ] `ranking_progress` 仅在新策略的名单冻结后增加 `shortlist_counts`。记录本词扣除前词入围后的唯一合格数、按排序入围数及文字和排名来源数、因名额排除的唯一商品数。各排序入围数 = 文字件数 + 补充件数。各排序可选数可能含重合 ID，不能直接相加。合格数 = 入围数 + 超额数，重复商品不重复计算。沿用 `expected` 和 `processed`，分别为本词名单长度和已取得终态件数。图片不可用、待复核及已确认入库分开显示。已确认入库 = 常规录取 + 择优递补。示例为“已入库 3/3 · 常规录取 1 件 · 择优递补 2 件”。详情保留真实视觉分，初筛来源和最终入库方式独立展示。
- [ ] 同步更新 `valid_progress`、`research_progress` 和详情接口，校验平台、词序、名额、合计、进度范围与快照版本。拒绝负数、浮点、布尔值、未知排序、单边超额和旧快照伪造新字段。在 `$A/domain/homepage_selection.py` 的 `decision_page` 对新快照补充文字分、命中项、入围来源和原页位置，在工作台详情中与视觉分分栏展示。复用已有公司权限和分页。公开接口只返回汇总与已有授权字段，隐藏内部曝光、截图路径及浏览器信息。
- [ ] 验证四组搜索与评分进度相互独立。某组没生成或因录满提前停止时显示原因。刷新、换租约、图库写入重试后，工作台计数与回执一致，完成数不随重复回执增加。
- [ ] 运行 UT `test_ranked_report test_homepage_flow test_mercado_homepage_selection` 和下列命令。红灯复现旧显示，绿灯后提交 `feat: report per-term homepage selection and scoring progress`。

```bash
node --test "$W"/tests/homepage_selection.test.cjs "$W"/tests/shein_group_workbench.test.cjs
"$PY" deploy/mercado/tests/run_optimization_odoo.py --http --browser
```

## 第五阶段　回归、部署与真实验收

### 任务 5　发布前验证

**文件**　更新 `$D/homepage-visual-selection-release.md`，保存版本、验收表和回退步骤，按任务 6 修订旧手册的 V5 前提和空闲检查。引用[现有发布手册](../../../deploy/mercado/docs/shein-four-search-groups-release.md)的 D1、D2、D4、D5、D6 和 D10，沿用其服务名、数据库身份检查、等待条件和进程检查命令。

- [ ] 测试覆盖 SHEIN 和美客多有 1、2、3、4 个有效词的任务。4 个词均耗尽时，SHEIN 最多 8 个完整排序首页，美客多最多 4 个首页。两个平台每个任务最多 80 个不同的入围 ID。检查第一词满额后没有下一词调用，最后一词少于 K 且至少 1 件成功时显示部分完成。零成功不得通过验收。若通过硬性校验且图库能够确认成功的商品有至少 K 件，则必须实际入库 K 件，即使所有视觉分均低于 75。
- [ ] 用已有离线、授权且有完整评分的样本复算文字入围名单，分品类记录全量视觉合格前 K 名保留率（分母为实际合格数和 K 的较小值，零分母记为不适用）、排名补充入围数及最终录取数、入围最高视觉分与全量最高分的差、未满 K 的案例和节省的视觉件数。排除 #862。缺少充分样本标为未验证，禁止给出确定提速比例。通过离线复算对比纯文字前 N 名和混合名单，列出因预留名额挽回和遗漏的商品数，不发起额外线上请求。若出现全量能满 K、入围后无常规合格项，先审查标题与原图特征匹配，修订规则并回归后再扩围。
- [ ] 运行全部测试并保存退出码。临时空白 PostgreSQL 集群先安装正式旧版，再用候选代码升级一次，验证历史任务读取和新建快照。隔离测试禁止连接正式库。最后一行使用本机现有隔离升级脚本，运行前核对旧插件目录为尚未快进的 `$R`，临时集群使用独立 socket 和空白库，禁止使用正式配置。脚本不在版本库中，其他机器从 `run_optimization_odoo.py` 派生同样的双阶段流程。

```bash
set -e
git diff --check
"$PY" -m unittest discover -s "$W/tests" -p 'test_*.py'
node --test "$W"/tests/*.test.cjs
"$PY" deploy/mercado/tests/run_optimization_odoo.py --http --browser
"$PY" .superpowers/sdd/2026-12-19-mercado-v5-release/upgrade.py --http --browser
```

- [ ] 要求全部命令退出码 0，Odoo 安装与升级均无失败和错误。记录样本统计、脚本版本及测试摘要，提交 `docs: document hybrid shortlist verification and release checks`。

### 任务 6　切换正式运行目录

- [ ] 按任务 5 更新后的手册执行 D1、D2 的只读检查。研究服务已启用 V5，核对 `SHEIN_FOUR_GROUP_SNAPSHOTS=all`、`SHEIN_AUTO_ROUND_SUBMIT=v5` 和 `OPTIMIZATION_RESEARCH_SCOPED=1`，移除手册中仅用于首次启用前的 off 断言，跳过修改旧开关的 D7。旧空闲函数将所有 running 视作在途，按实际租约、排队状态、已派发请求、账本和回执逐项核实。仅经核实的历史非活动记录可从阻断清单排除，保留记录不改状态。升级前后复用更新后的空闲检查。核对候选提交包含美客多 V5 搜索、视觉配额及现有恢复修复。记录正式 SHA、模块版本、开关原值和服务状态。确认正式库为 `db_target.CLOUD` 指向的 `mercado`。不做数据库和本机账本备份。
- [ ] 暂停新提交，排空租约和在途写入，结果不明的外部请求先核实。设置 `meli_optimization.homepage_visual_` 前缀下的 `shein=off`、`mx=off`、`batch=1`、`shortlist=title-rank-v1`。保持原有 SHEIN V5、自动提交、研究隔离及旧试点名单配置。用 Odoo 系统参数写入并回读开关，若当前配置不同先核实变更范围。按 D4 依次停止研究服务、Web。快进失败时停止切换，重新集成后全量验证。
- [ ] 在 D1 和 D2 已定义变量、D4 完成后执行 D5。以下命令仅在维护窗口运行。

```bash
set -e
cd "$R"
test "$(git branch --show-current)" = 19.0
test "$(git rev-parse HEAD)" = "$OLD"
test -z "$(git status --porcelain)"
git merge --ff-only "$NEW"
test "$(git rev-parse HEAD)" = "$NEW"
check_shein_release_idle
"$P" odoo-bin -c "$R/.local/odoo.conf" -d mercado -u meli_optimization \
  --stop-after-init --no-http --max-cron-threads=0 --logfile="$OUT/upgrade.log"
```

- [ ] 升级退出码必须为 0 且模块状态为 installed。按 D6 启动 Web，检查健康接口、登录页、历史详情和前端资产。检查采集扩展能力，仅在版本不匹配时重载。启动研究服务，核实 PID、工作目录、宿主心跳和实际认领能力。

### 任务 7　分批开放与回退

仅在批准真实测试后，使用其他已获授权的商品新建普通任务，`card_only_acceptance=False`。每批验证通过后再开下一批。使用 V5，无旧策略对照任务。

| 批次 | 开关和样例 | 必须观察到 |
|---|---|---|
| 1 | `shein=dress`，单件裙各跑 K=1、K=3 | 两个排序首页先完成。满额时每边恰好 8+2，不足时验证实际件数。全部入围有结论后才录取。录满即停 |
| 2 | `shein=apparel`，`profiles=pants_set.v1,skirt_set.v1`，裤装、短裤、裙装套装各 K=2 | 套装组成正确，重复商品仅判一次，同分排序稳定 |
| 3 | `mx=dress.v1`，验证后加入 `pants_set.v1,skirt_set.v1`，每类 K=3 | 西语最多四词，每词默认首页最多 16+4，能按 MLM 商品回执核对各组入库数 |

- [ ] 每批只在受控窗口打开相应品类，创建快照后先确认 V5、限额版本、择优递补版本、平台、排序、品类和 K 均正确。验收中暂停同类其他新提交，最后只保留已通过验收的平台及品类。每单记录快照号、任务号、K、各组和各排序的曝光及去重数、两种入围来源数及各自处理件数、视觉常规合格数、常规及递补各自真实入库件数、剩余名额、停止原因。分别计时首页采集、视觉、图库和总耗时。区分达到时间预算与候选不足。每个用户可见入库结果必须有对应回执，不能重复入库。
- [ ] 把零入库标成任务成功、候补可用却提前结算、硬拒商品入库、预留名额分配错误、超额、残页评分、未评完即录取、跨租约漂移或回执不符均暂停对应平台。移除问题品类或关闭对应平台入口，再检查新快照。禁止仅关闭 `shortlist` 使任务意外恢复全量评分。已有任务按冻结策略处理，未知写入先核实，保留历史记录。需要代码回退时发布兼容已写入格式的修复提交，不强制重置运行分支。
- [ ] 记录验收结果及未覆盖项，提交 `docs: record homepage shortlist rollout and acceptance`。按本次发布授权决定远端同步范围。如获授权，按 D10 正常推送并核对远端 SHA。5 分钟、30 分钟和下一业务日检查耗时、未满额率、重复率及未决回执。

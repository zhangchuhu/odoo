# SHEIN US 视觉评分、三排序与择优入库实施计划

> **For agentic workers** — REQUIRED SUB-SKILL — Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**目标**　同一个源商品任务内，先按服装相似度筛选，再按综合分动态择优，只给最终入选和确认需要递补的商品下载图库。

**架构**　复用 V4 词表、卡片证据、原有视觉硬条件和图库回执。Worker 和 Odoo 从同一纯 Python 模块计算分数。按任务保存多次曝光、单件判断、冻结名单与导入状态，排序和批次都不更改原始词表。

**技术栈**　Python 3.13、SQLite、Odoo 19、PostgreSQL、OWL、Chrome 扩展和 Node 测试。基线提交 `b7f466f9b`。

**需求依据**　[配套设计与验收口径](../specs/2026-12-19-shein-visual-ranking.md)。既有 [V4 关键词研究设计](../specs/2026-12-18-shein-keyword-research.md) 继续约束词源和封存恢复。本文记录本地实施进度，未更改线上行为。

## 全局约束

- 首版仅覆盖配套设计限定的新 V4 连衣裙任务。策略名 `shein-ranked-v1`，与搜索词版本 4 分开。默认关闭，先按快照灰度。保留单排序、单件模式，评分、批量、多排序可以分开验证。
- 评分权重、公式、候选门槛和停止条件以配套设计为唯一口径。任何筛选都不能突破公司、快照、原图摘要和当前租约校验。候选图 ID、SHA256 和判断必须一一对应。
- 既有计划不重排，已确认的商品不重传，未知提交先查回执。不得直接修改正式任务表、取消旧任务或为回放触发真实采集。
- 每阶段先写失败用例，再实现、复跑并提交。所有命令在仓库根目录执行，以下命令先设一次环境。W 指 Worker，A 指 Odoo 模块。文件清单中相同前缀沿用这两个变量。

```bash
export W=deploy/mercado/optimization_worker A=deploy/mercado/addons/meli_optimization
export PYTHONPATH=deploy/mercado:deploy/mercado/optimization_worker/tests
export PYTHONDONTWRITEBYTECODE=1
git status -sb
git rev-parse HEAD
```

## 重点复查

1. 75 分边界、未知指标和不适用项不得因四舍五入或缺失值而误入选，见任务 1。
2. 同一商品多词、多排序、首图变化或租约更新不能复用错误图片的判断，见任务 2、6。
3. 五件中一件串图、缺失或回执重放不应污染其余四件，见任务 4。
4. 截止时仍有任务在途、后到高分及导入结果未知不能导致多入库或误报满额，见任务 3、7。
5. 排序标签先变、卡片尚未刷新或结果完全相同时，必须确认当前首页归属，见任务 5。

## 文件与接口分工

| 模块 | 主要职责 |
|---|---|
| A/domain/visual_ranking.py、A/domain/contracts.py、A/domain/__init__.py | 新建纯评分函数，验证可选的新结果格式，通过 W/domain.py 共享 |
| W/visual_candidate.py、W/card_sales_v3.py、W/card_sales_v3_pipeline.py | 识别原始属性、执行硬条件、复算分数 |
| W/ranked_pool.py、W/ranked_rounds.py | 新建任务候选池、预算和排序轮次记录 |
| W/card_only.py、W/tiered_search.py、W/term_search.py、W/homepage_gallery.py | 改造新策略的轮次推进和结束条件 |
| W/collector_cli.py、W/research_return_bridge.py、W/interactive_dispatcher.py、W/RESEARCH_BRIDGE.md | 冻结策略、批次与回执协议、执行说明 |
| W/shein_extension/ | 确认排序与结果就绪，导出带排序证据的首页 |
| W/visual_v3_finalize.py、W/research_upload.py、A/models/library.py | 只导出入选项、校验排名和回执，处理递补 |
| A/models/workbench.py、A/static/src/workbench* | 任务进度、类似爆款列表、分项解释 |
| W/search_term_metrics.py、deploy/mercado/scripts/ | 回放、分排序增量和试点报告 |

## 第一阶段　评分引擎和真实样本回放

### 任务 1　定义结构化特征与确定性评分

**文件**　新增 A/domain/visual_ranking.py、W/tests/test_visual_ranking.py。修改 A/domain/__init__.py、A/domain/contracts.py、W/card_sales_v3.py、W/visual_candidate.py。

**接口**　`normalize_features(raw: dict, *, role: str) -> dict`、`score_dress(source: dict, candidate: dict, metrics: dict, hard_level: str) -> dict`。返回 version、eligibility、matched_weight、comparable_weight、source_weight、visual、market、total、parts、reasons。数值输出使用定点整数字段，visual、market、total 以万分之一分为单位。归档分子分母用于精确判档。

- [x] 写 `test_score_boundaries`、`test_missing_and_conflict` 和 `test_deterministic_ties`。断言 `score(90,1250,250,4.5).total == 840000`（测试辅助函数构造 90 分特征），`74.999 < 75` 即使显示 75.00 也不能入池。断言未知领型、可核对比例 79%、原图权重 69 分为 review，裙长和袖长冲突为 reject，缺评价贡献 0。缺件数证据不可按单件处理。
- [x] 运行 `.venv/bin/python -m unittest test_visual_ranking -v`，应因模块缺失失败。
- [ ] 按设计实现固定枚举及权重表。每项记录 `status=known|unknown|not_applicable` 和 value，规范化大小写、空格、连字符和已有长度别名。枚举示例 `shirt_collar / v_neck / round_neck / other`、`button_front / zip / pullover / other`。未识别值为 unknown，other 不能自动与 other 相等。单件证明使用独立 garment_kind 字段。先调用现有 assess_visual，再评分。AI 只回属性和图片引用，禁止接收 AI 自报分数。
- [x] A/domain/contracts.py 的 validate_research_candidates 增加可选 ranking 校验，固定版本和字段白名单。Worker 和 Odoo 各自调用共享函数核对分数，同一输入序列化后结果一致。老结果没有 ranking 时保持原校验。
- [x] 在共享模块增加 `metric_bounds(card: dict) -> dict`，只解析已核验卡片上的原文。复用 W/collector_import.py 的 _number 和 W/card_only.py 的 qualifying_metrics 测试口径，先将通用数值解析提取到共享域，保持其他平台原行为。新增 `test_display_lower_bound`，断言 `500+` 得到 review_lower_bound=500 且精确 review_count 仍为空，`1.2k+` 对应 1200，未知与负数不贡献分数。不能将下界写成精确值。
- [x] 复跑上条测试及 `.venv/bin/python -m unittest test_card_sales_v3 test_card_sales_v3_pipeline`，应全部 OK。提交 `feat: score verified dress features with a shared deterministic rule`。

### 任务 2　封存策略、任务内去重与离线回放

**文件**　新增 W/ranked_pool.py、W/tests/test_ranked_pool.py、deploy/mercado/scripts/replay_ranked_dresses.py。修改 W/collector_cli.py、W/research_launchd.py、W/card_sales_v3_recovery.py、W/visual_candidate.py。

**接口**　`freeze_policy(record, claim, settings) -> dict | None`、`record_exposure(db, scope, exposure, *, fence) -> str`、`save_decision(db, scope, decision, *, fence) -> dict`。scope 为公司、快照、任务、不可变策略与词表摘要；授权请求 ID、租约 epoch 是写入凭证，续租后不能另起候选池。

- [x] 写 `test_exposure_scope_and_recovery`。同 ID 在两个词三种排序出现六次，应有六个来源、一个候选和一次有效判断。断言 `len(pool)==1`、`len(exposures)==6`。补首图缺失后出现可用图、相同图不同 ID、同 ID 不同快照、过期 epoch、已选首图摘要被篡改、旧任务恢复。
- [x] 运行 `.venv/bin/python -m unittest test_ranked_pool -v`，预期红测。
- [x] 只在首次绑定符合范围的计划时读取 `SHEIN_RANKED_SNAPSHOTS=off|all|逗号分隔的正整数`、`SHEIN_RANKED_BATCH=1|5`、`SHEIN_RANKED_SORTS=single|triple`。默认 off、1、single。按白名单透传到 scoped Worker，配置错误关闭新策略。将策略、K、预算、排序顺序、评分版本、源图与原始词表摘要写入随计划校验的独立策略记录，旧任务缺记录继续旧逻辑。不能重算已签名的原始词表。
- [x] 在现有 Worker 账本增加 ranked_exposures、ranked_items、ranked_state。曝光主键含 scope、词序号、排序、批次、卡位，商品主键为 scope、平台、商品 ID。使用首个有效完整卡片，保留后续曝光来源。摘要变动不覆盖已评图，图证据丢失转复核。写入前后检查 fence，同键异内容拒绝。恢复需先通过现有 restore_scope 授权，核对源图、策略和证据摘要再关联新请求。
- [x] 实现 `replay_ranked_dresses.py --task 840 --epoch 2 --read-only`，以 mode=ro 打开指定历史账本，在内存建候选池。旧样本缺少新字段报告 unknown、缺失率和复核原因，禁止从商品标题补视觉特征。仅有人工补标的样本可计算完整新分数。
- [x] 复跑本组及 `.venv/bin/python -m unittest test_card_sales_v3_recovery test_shein_research_terms test_home_suggestion_bootstrap`。在有历史账本的目录对 #834 第 5 次和 #840 第 2 次各回放两次，摘要必须一致。提交 `feat: persist ranked candidates and replay evidence by task`。

## 第二阶段　动态排名与延迟入库

### 任务 3　先做单排序、单件判断的完整候选池

**文件**　修改 W/ranked_pool.py、W/card_only.py、W/tiered_search.py、W/homepage_gallery.py、W/card_sales_v3_pipeline.py、W/visual_v3_finalize.py、W/research_return_bridge.py。新增 W/tests/test_ranked_rounds.py。

**接口**　`rank_pool(items: list[dict], k: int) -> tuple[list, list]` 返回正选和递补。 `decide_next(state: dict, now: datetime) -> dict` 返回 search、visual、freeze、gallery、paused 或 finished 及原因。

- [x] 写 `test_late_winner_and_stop`。模拟 K=10，第一词第 10 名 V=76，第二词新候选 V=96 且综合分更高，断言被替换者无下载请求。再测高分满额、仅 9 件、两词无改善、无效首页不计停次、100 件上限和预算跨重启。运行 `.venv/bin/python -m unittest test_ranked_rounds` 验证失败。
- [x] 新策略单独分流，保留普通 next_round。将“通过数达到 K 即停止”和“每轮先入图库”替换为“完成当前词→更新池→判断是否冻结”。按设计先 15 再 10，每 5 件或单件重排。单排序先沿用现有默认首页。完成一个词后只保存轻量轮次检查点，不生成图库上传意图。
- [ ] 以任务累计执行秒计预算，按心跳增量落盘，进程重启不重复累计，外部等待时冻结计时。25 分钟截止后不再派新候选，已确认结果纳入排名。30 分钟到达后将 Worker 的 paused 映射到 Odoo 现有 waiting 和独立原因 ranked_budget_exhausted。与 W/research_service.py 的自动恢复逻辑隔离，操作者明确续采后另给 5 分钟图库预算，只处理剩余图库。取消优先，禁止自动恢复取消任务。
- [x] 复跑本组及 `.venv/bin/python -m unittest test_card_only test_card_v3_end_to_end test_card_v3_result_tiers`，验证旧路径输出不变。提交 `feat: select top K across rounds before gallery work`。

## 第三阶段　批量视觉判断

### 任务 4　每批最多 5 件，逐件验证与补判

**文件**　新增 W/visual_batch.py、W/tests/test_visual_batch.py。修改 W/visual_candidate.py、W/research_return_bridge.py、W/research_bridge_protocol.py、W/interactive_dispatcher.py、W/RESEARCH_BRIDGE.md。

**接口**　新增桥接操作 `visual_batch_next(data={})`、`visual_batch_save(data={batch_id,items})`。每个 item 必须带 identity、photo_sha256、receipt_id、submission_id、features 和可见差异。响应只返回 accepted_ids、retry_ids、review_ids 与 next_stage。

- [x] 写 `test_partial_batch_replay`。五件乱序回传，其中第 3 件图片摘要错误，应满足 `accepted_ids == [A,B,D,E]`、`retry_ids == [C]`，重复提交不增加计数。补测多余 ID、重复 ID、尾批 2 件、旧租约迟到、不同商品交换图片、单件连续两次失败和取消。
- [ ] 运行 `.venv/bin/python -m unittest test_visual_batch` 确认红测。先验证实际宿主能在一次判断中可靠读取一张源图及五张独立候选图，检查图片顺序与清晰度。若平台只能逐张读取，保留单件模式，不能用五次串行调用冒充批量性能。
- [x] 实现 `reserve_batch(db, scope, size, *, fence) -> dict` 和 `accept_batch(db, scope, packet, *, fence) -> dict`。批次 ID 绑定计划、源图摘要、序号和有序商品图摘要，逐件绑定回执及提交 ID。用独立保存点写入有效项。批次归属错整批拒绝，单件串图或重复 ID 只隔离相关项。每个异常项最多单独重试一次，再失败转复核。未知结果先对账。批次恢复仅返回未确认项。
- [x] 修改现有单件顺序检查，以预留清单校验批量回执，保持原商品 ordinal。结算按已确认 ID 集合推进，不能用已完成总数作为数组下标。复跑本组和 `.venv/bin/python -m unittest test_research_return_bridge test_direct_collection_dispatch test_ranked_rounds`，要求通过。提交 `feat: validate five-image dress review batches per item`。

## 第四阶段　增加三排序首页采集

### 任务 5　先验证页面切换和扩展回执

**文件**　新增 W/shein_extension/sort_guard.js、W/tests/shein_sort_guard.test.cjs。修改 W/shein_extension/manifest.json、home_collector.js、term_collection.js、term_background.js、W/interactive_dispatcher.py、W/RESEARCH_BRIDGE.md。

**接口**　`readSort(document) -> string | null`、`waitForSortedPage(expected, before, timeoutMs) -> Promise<object>`。排序码 popular、rated、recommend 分别映射 Most Popular、Top Rated、Recommend。只在带排序要求的新任务使用。

- [ ] 在授权的测试浏览器手动切换三种排序，记录真实选中状态、URL、第一页指示、加载开始与结束信号、结果容器变化。检查是否保留词和 fragment。测试夹具只保留必要的匿名 DOM。上线前不猜 URL 排序参数。
- [x] 写 `sort label changes before cards`、`same cards after verified refresh`、`wrong query`、`old extension`、`captcha stops collection`。运行 `node --test "$W/tests/shein_sort_guard.test.cjs"`，确保当前缺少守卫时失败。
- [ ] 在任务专属页由宿主通过可见菜单切换，扩展复核关键词、站点、排序、首页和渲染完成。新排序需有刷新完成证据，不能仅等固定秒数，也不能要求商品列表一定不同。保留同排序、同页且已确认的初次加载路径。单次等待上限 20 秒，超时重试一次，仍失败保留断点。登录或验证码走原有等待流程，不能计空页。排序确实不存在才记 unavailable。
- [x] 新版回执增加 sort_code、sort_label、round_id、page、query、页面截图摘要与刷新证据。整个批次核对同一排序，排序改变则中止该批。旧扩展缺少能力时在新任务开始前明确提示升级。复跑 `node --test "$W/tests/shein_sort_guard.test.cjs" "$W/tests/shein_term.test.cjs" "$W/tests/shein_direct_search.test.cjs"`，预期零失败。提交 `feat: verify SHEIN sort and first-page readiness`。

### 任务 6　Worker 分离词序号和排序轮次

**文件**　新增 W/ranked_rounds.py、W/tests/test_ranked_sort_recovery.py。修改 W/term_search.py、W/tiered_search.py、W/card_sales_v3_checkpoints.py、W/card_sales_v3_receipts.py、W/card_sales_v3_recovery.py、W/home_collection_checkpoint.py、W/research_return_bridge.py、W/search_term_metrics.py。

**接口**　`next_sort_round(db, scope, terms, *, fence) -> dict`、`commit_sort_packet(db, scope, packet, *, fence) -> dict`、`restore_ranked_rounds(db, old_scope, new_scope, *, authorize, fence) -> None`。

- [x] 写 `test_nine_terms_twenty_seven_rounds` 和 `test_resume_second_sort`。断言 `len(terms)==9`、`len(rounds)==27`。第 2 词 Top Rated 第 3 批中断后，恢复只能重发未确认批次。跨词、跨排序和过期令牌拒绝。相同词三种排序遇到同一商品仅判断一次。
- [x] 运行 `.venv/bin/python -m unittest test_ranked_sort_recovery` 确认红测。保留 seal_query 的 0–8 序号和唯一词约束。新建 ranked_rounds、ranked_packets，键为 scope、query_index、sort_code 和分片序号。每轮 token 绑定计划、请求、租约、词、排序及起始批次。历史请求不解析新协议。每轮独立验证视口、锚点和最后一页回执，保留已确认截图。不得把三种排序写成三个重复关键词。
- [x] 新策略将已验证分片转成曝光记录。每轮单独保留证据引用，向旧版视觉队列投影唯一候选及其原始卡片引用。新策略的证据导出和恢复按选中曝光查询 ranked_packets，禁止仅用 query_index 查找另一排序的截图。当前词三排序完成或有明确缺项后才派视觉任务。三排序均缺失时暂停。恢复先核验历史证据再签发新 token。
- [x] 增加按词、排序的曝光、首次新增、进入视觉、合格、最终入库、耗时统计。另列同词不同排序的交集，区分顺序影响。复跑本组及 `.venv/bin/python -m unittest test_term_search test_card_sales_v3_checkpoints test_card_sales_v3_receipts test_card_sales_v3_recovery test_search_term_metrics`。提交 `feat: checkpoint and deduplicate SHEIN homepage sorts`。

## 第五阶段　冻结入库、工作台及上线

### 任务 7　按冻结排名下载并核对实际入库

**文件**　修改 W/visual_v3_finalize.py、W/homepage_gallery.py、W/research_upload.py、W/research_result_candidates.py、W/research_service.py、A/domain/contracts.py、A/models/library.py、A/models/optimization.py。新增 W/tests/test_ranked_gallery.py、A/tests/test_ranked_gallery.py，注册 A/tests/__init__.py。

**接口**　`freeze_winners(db, scope, reason, *, fence) -> dict` 固定有序正选、候补、评分明细、证据摘要、停止原因和名单摘要。`next_import(db, scope, receipts, *, fence) -> dict` 返回 next、reconcile、paused 或 finished。

- [x] 写 `test_receipt_before_replacement`。K=2，A 已入库、B 超时，禁止上传 C。查得 B 已入库则结束，确认 B 不可用才递补 C。断言 `len(success_ids)<=2`，重启后 A 不重复导入。补测 K=10 只有 7 件、零合格、取消、伪造分数、跨公司查询、名单摘要变化。
- [x] 运行 `.venv/bin/python -m unittest test_ranked_gallery` 确认失败。新策略显式绕开 save_all 和逐轮上传，在 freeze 后才允许图库操作。复用现有 research_candidate_import_status 和 recovery 按原请求、商品和变体查回执。保留同款历史图库保护，禁止删除已导入记录。冻结后不因补图改变分数；递补保留原排名和实际入库顺序。
- [x] Odoo 复核任务范围、硬条件、原始指标、分数和有序名单摘要。结果分别记录已导入、已跳过、待核对、取代关系及停止原因。新策略增加预算和高分达标等合法原因，不能伪造 search_plan_exhausted。重试仅续处理未确认项。原有自动导入不得把候补再次全量导入。
- [ ] 复跑 Worker 用例和 `.venv/bin/python deploy/mercado/tests/run_optimization_odoo.py`，预期临时数据库零错误。提交 `feat: import frozen winners with receipt-safe replacements`。

### 任务 8　工作台明确展示分数与进度

**文件**　修改 A/models/workbench.py、A/models/library.py 的 research_progress、A/static/src/workbench.js、workbench_helpers.js、workbench.xml、A/tests/test_workbench.py、A/tests/test_workbench_browser.py。同步 W/research_return_bridge.py 的进度字段。

**接口**　`ranking_progress` 含 term、sort、unique_count、evaluated_count、qualified_count、unreviewed_count、k、kth_visual、min_selected_visual、budget_seconds_left、phase、stop_reason。按任务 ID 和商品身份关联 ranking，列表以综合排名升序展示。

- [x] 加入 `test_ranked_gallery_current_snapshot_only`、`test_legacy_score_absent`、`test_provisional_to_final`，当前任务和历史记录共用商品时不能串分。先运行 `.venv/bin/python deploy/mercado/tests/run_optimization_odoo.py --http --browser` 验证新断言失败。
- [x] 任务页显示“第 2/9 词 · Top Rated · 去重后 42 件 · 已评 15/100 · 暂定入选 8/10”。第 K 名视觉分与入选最低视觉分分开，高分早停检查后者。类似爆款展示商品、视觉分、综合分、销售证据、首次来源、排名及状态，展开查看匹配、差异、未知和递补原因。缺证据显示“未提供”，旧任务显示“未评分”。复用现有访问权限，不下发本地路径、令牌或原始内部回执。
- [ ] 复跑浏览器测试，检查窄屏、历史任务和两家公司隔离。提交 `feat: explain ranked results and collection progress in the workbench`。

### 任务 9　试运行、对照和回滚

**文件**　新增 deploy/mercado/scripts/report_ranked_dresses.py、W/tests/test_ranked_report.py，更新 W/RESEARCH_BRIDGE.md。接口 `report_runs(baseline: list[dict], trial: list[dict]) -> dict`，输出按款汇总与逐排序边际收益，未执行和真实零结果分开。

- [x] 为报告写 `test_missing_is_not_zero`、`test_macro_precision`。断言两款命中 8/10、1/2 时按款等权准确率为 65%，同时单列满额率和合格数量。未执行记录为 null，零入选款单列且不得凭空算高准确率。先运行 `.venv/bin/python -m unittest test_ranked_report` 验证失败，完成报告再复跑。
- [x] 依次执行以下回归。Python 和 Node 全部通过，Odoo 临时集群无失败，差异检查无输出。保留提交号、用例数和日志。提交 `test: verify SHEIN ranked rollout and document recovery`。

```bash
.venv/bin/python -m unittest discover -s "$W/tests" -p 'test_*.py'
node --test "$W"/tests/shein*.test.cjs
.venv/bin/python deploy/mercado/tests/run_optimization_odoo.py --http --browser
git diff --check
```

- [ ] 在隔离环境检查 3 项开关都能经 launchd 传入。先用同一批至少 100 件、至少 5 款的有图样本，人工不看算法分独立标注。两人意见冲突时复核。固定原图、词表和卡片，比较旧排序、单件评分、5 件批量评分。历史样本没有的新字段在测试副本重标，不改正式证据。单独记录无法构造对照的样本。
- [ ] 建议上线门槛为入选前 K 的人工认可率至少 85% 且不低于同输入旧排序，入选数不低于旧方案合格数与 K 的较小者。硬冲突误入选、重复入库、串图、跨任务引用均为 0。单件与批量入选资格一致率至少 95%，批量每件中位用时较单件下降至少 25%，否则只开单件模式。对排序策略另做同词对照，比较三排序的新增有效候选、每分钟人工认可商品数和端到端耗时，收益未提高则保留单排序。
- [ ] 通过验收并获部署授权后，记录实际基线、配置、扩展版本、在途租约及备份。先部署能读取新旧结果的 Odoo 与前端，再部署兼容扩展并验证版本，最后空闲重载 Worker。先只给一个未启动快照开启单件单排序，再为新快照开启五件批量，最后加三排序。每一步检查真实搜索顺序、当前轮证据、排名、导入回执和工作台，至少 5 款试运行后评估扩大范围。
- [ ] 出现串图、越权、重复导入、无法续采或明显精度下降时，先设 `SHEIN_RANKED_SNAPSHOTS=off` 停止新任务进入。单独的性能问题可先将 batch 设 1 或 sorts 设 single。保留已封存任务的读写版本，待未确认提交核实且任务完成或明确暂停后再降级。不要关闭现有 V4 搜索词，不清空图库、任务表或账本。

## 人力和交付边界

单人开发粗估如下，前提是能获得测试站点、扩展源码和人工标注。真实页面切换信号以及批量识别能力是主要变量。先完成一、二阶段和第五阶段的基础入库及展示，就能验证单件评分择优；三、四阶段可分别关闭。首次运行面向测试副本，正式灰度另行验收。

| 工作 | 预计工程日 | 可验收产物 |
|---|---:|---|
| 一　评分、去重和回放 | 1.5–2 | 单件分数可复算、跨词去重 |
| 二　动态排名与预算 | 1–1.5 | 后到高分替换和停止逻辑 |
| 三　批量判断 | 1–2 | 逐件可追溯、失败隔离 |
| 四　三排序 | 1.5–2.5 | 排序确认、27 轮断点恢复 |
| 五　入库、界面与回归 | 2–3 | 真正只入选前 K、可解释、可回滚 |
| 合计 | 7–11 | 不含等待人工标注、线上样本积累和平台验证时间 |

## 本地验证记录

Worker 1362 项、SHEIN Node 72 项、Odoo 临时库 HTTP 与浏览器 357 项通过。无 HTTP 模式下视频 HttpCase 依赖本机端口，改用带 HTTP 模式跑全套。使用模拟回执验证单排序、九词三排序、截图绑定、批次隔离以及冻结证据。历史任务 834 第 5 次和 840 第 2 次仅只读回放，各两次摘要一致。旧证据不足以计算人工认可率。

未勾选项保留待验。未在真实 SHEIN 页面确认排序切换，未验收六图批量的真实速度和正确率，未进行人工盲标和正式灰度。工作台回归含本机 Chrome，未专门验收真实排名数据的窄屏展示。正式环境保留原配置。


独立复查后增加了批量通信套接字、跨排序恢复、坏缩略图隔离、预算边界、键盘切换和服务端递补名额回归。以 12 件测试卡片、K 为 10 运行两种排序模式。视觉 100 分的场景评完 10 件高分停止，另有 2 件未评。视觉 85 分的场景评完 12 件，连续两个词无改善后冻结，进入图库的仍为 10 件。模拟数据仅验证路径。

代码仍有以下试运行边界。单件连衣裙通过 garment_kind 判定，组件不适用在原有视觉判定层处理，普通未知属性按未知计。当前计时从绑定采集计划开始，需实测首次领取至绑定的时间和等待恢复。三排序和批量都保持关闭。临时数据库回归没有触发外部站点入库。

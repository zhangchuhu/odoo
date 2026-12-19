# SHEIN 与美客多全任务 50 件候选池 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**目标**　每个搜索词独立采集、核验、保存，按优先级补足最多 50 件不同商品。完成整池视觉评分后统一排名，按真实入库回执补足 K 件。

**架构**　沿用 Odoo 19、Python Worker、SQLite 采集账本、PostgreSQL、OWL 和现有 Chrome 扩展。Worker 保存每页证据和每个词的候选清单，Odoo 用相同的纯函数独立复算。仅保留一套新任务执行流程。历史任务只读。

**设计依据**　本次讨论及[首页择优设计](../specs/2026-12-19-homepage-visual-selection.md)、[上版配额计划](2026-12-19-homepage-visual-quota.md)、[首单验收记录](../../../deploy/mercado/docs/homepage-visual-selection-release.md)。本方案替换每词 20 件和每词单独入库的规则。任务 1～8 已在开发分支实施，测试结果与边界见[发布记录](../../../deploy/mercado/docs/homepage-visual-selection-release.md)。任务 9 尚未切换，任务 10 的真实验收继续暂停。下列清单保留原设计和测试命名建议，实际用例按模块合并。普通 V5 版本由代码固定，实时参数只控制品类许可，不能降回旧协议。

## 全局约束

- 范围为两站 V5 普通爆款研究任务 `research.bestseller`，含独立入口及商品优化中调用同一研究链路的入口。仅对明确启用的单件裙、裤装套装、裙装套装执行。保留公司、店铺和平台隔离。公司图库、链接直采、Temu、生成图片、单件上衣和下装不改。
- V5 执行已封存的 1～4 个有效词，顺序为精准、相似款、扩展（类别＋人群＋风格）、兜底（类别＋人群）。美客多沿用西语。跳过已被 V5 去重的词，不临时造词。无有效词时明确等待。
- N 为已入围的唯一商品数，0 ≤ N ≤ 50。K 为需要取得的不同商品入库回执数。建议新模式只允许整数 1～50，超过上限在创建前提示修改，不能静默截断。销售门槛、广告排除、证据校验、变体与原图归属沿用现行规则。
- SHEIN 固定 Most Popular、Top Rated 两个完整首页，每页独立落盘，双页完成才合并该词。美客多 México 每词一个默认首页。完整指服务端能复核正确词、排序、首页、连续批次、截图和真实页尾或明确空页。页面报错不算空页。
- 结束搜索仅有两种正常原因，`pool_full` 或 `terms_exhausted`。满 50 优先。词间只补缺额，后词不挤掉前词。未完成的搜索不入池。冻结后不因低分、硬拒、缺图、图库失败或 K 未满而搜索第 51 件。失败重试沿用原商品与已保存证据。
- 继续逐件评分（batch=1），不改变搜索生成，不引入相近特征部分得分、五图批评、自动切换排序或图库批量回传。保留 25 分钟新搜索/评分限制、30 分钟图库派发限制及现有恢复额度。到限保存并等待，禁止拿半成品结算。
- 75 分为常规录取线。结构冲突、证据不足、不可判定、图片不可用始终排除。通过硬校验且有有效视觉分的其余商品按分数递补，无额外下限。入库为零不得报成功。新策略不承诺必有有效商品，也不承诺固定耗时。

## 复核重点

1. 两排序高度重叠，先选热门可能抢走高分页仅有的商品。可做到 25/25 时优先平衡，不能漏掉仍可补足的商品。
2. 第一词已满且后面还有三词时可以递补。伪造满池、缺页或漏评分不能放行。
3. 第二词中断后，第一词和第二词已完成的排序页仍可用。过期和跨租约迟到数据不能进入名单。
4. 第四词高分应排在第一词低分之前。回执丢失、并发确认和同商品重试不得多入库。
5. 旧任务不能通过工作台、自动重试、验证码恢复或过期租约恢复进入新流程。历史得分和已有图片保持可读。

## 操作顺序与完成判据

```text
保存当前词每个排序的批次与页尾 → 词级初筛与去重 → 累计 N
    ├─ N < 50 且仍有有效词 → 进入下一个词
    ├─ N = 0 且词已耗尽 → 等待处理
    └─ N = 50 或 0 < N < 50 且词已耗尽 → 封池
封池 → 全部 N 件有结论 → 后端复核统一排名 → 逐件采图库并核回执
    ├─ 未知写入 → 只对账，不补位
    ├─ 已确认 K 件 → 满额完成
    └─ 所有可录取项耗尽 → 正数报部分完成，零件报等待
```

**取舍**　第一词只要有足够多的有效商品，后词即使潜在相似度更高也不会再参与。排名最优仅指这批最多 50 件。第一词只有 1 个入围也要继续补池，即使 K=1。与原先首轮即录满的任务相比，评分有可能由 20 件增至 50 件。主要收益来自减少不必要的搜索、限制全任务评分量与保留进度，不能保证每单都更快。

## 修改边界与准备

| 位置 | 职责 |
|---|---|
| A/domain/homepage_shortlist.py、homepage_selection.py、homepage_profiles.py、visual_ranking.py | 复用文字初筛、定义新评分表、独立校验全局名单和排名 |
| 新增 A/domain/global_pool.py，A/domain/__init__.py 导出 | 纯函数，统一补位、封池、录取顺序，Worker 通过 W/domain.py 加载 |
| W/homepage_policy.py、ranked_rounds.py、ranked_pool.py、homepage_pool.py、mercado_homepage.py | 分页回执、跨词累计、持久化和恢复 |
| W/visual_batch.py、homepage_submit.py、shein_round_submit.py、research_return_bridge.py | 全局评分队列、证据时效与一次最终提交 |
| W/homepage_gallery.py、ranked_gallery.py、research_service.py | 入库逐件对账、续租、领取及故障恢复 |
| A/models/library.py、collection_start.py、optimization.py、workbench.py | 快照封存、历史隔离、后端复算、状态与回执 |
| A/static/src/workbench.js、workbench_helpers.js、workbench.xml，W/interactive_dispatcher.py、RESEARCH_BRIDGE.md | 展示两套计数，更新操作指令和错误提示 |

开发基线为 `codex/shein-keyword-research` 的 `d929b3649`，本地运行 `19.0` 为 `22d668510`。实施时从开发树根目录重新检查，保护他人变更。以下每个任务先添加列出的测试，再运行对应命令确认因目标功能缺失而失败，之后实现并复跑。UT 要求 OK，Node 要求零失败，Odoo 要求退出 0 且无失败、错误。每个任务单独审查改动，按文件暂存并在 `git diff --cached --check` 通过后提交。

```bash
export W=deploy/mercado/optimization_worker
export A=deploy/mercado/addons/meli_optimization
export R=/Users/hugo_1/Workspace/PythonProject/odoo
export PY="$PWD/.venv/bin/python"
export PYTHONPATH="$PWD/deploy/mercado:$PWD/$W/tests${PYTHONPATH:+:$PYTHONPATH}"
git status --short --branch
git -C "$R" status --short --branch
git log --oneline 19.0..HEAD
git merge-base --is-ancestor 19.0 HEAD
```

## 第一阶段　确定新任务范围与名额

### 任务 1　冻结快照，关闭旧任务的执行入口

- [ ] 在 A/tests/test_collection_start.py、test_homepage_selection_odoo.py 增加 `test_pool_snapshot`、`test_legacy_read_only`、`test_legacy_resume_routes`。断言新快照 `shortlist.version == 'global-pool-v2'`、`shortlist.limit == 50`、`batch == 1`，K=0、51、布尔值被拒绝。旧任务可查看分数、图片和回执，重新领取、恢复和重放均被拒绝。非目标任务不受影响。
- [ ] 运行 `"$PY" deploy/mercado/tests/run_optimization_odoo.py --http --browser`。确认两站创建入口均覆盖。
- [ ] 在 A/domain/global_pool.py 定义 `policy(platform: str) -> dict`，返回 version、limit、sorts、text_share=80、weights_version='structure-v2'。在 A/domain/homepage_selection.py 的 settings 和 A/domain/homepage_shortlist.py 的 active 中接入版本及字段校验，快照同时写入 `admission='global-fill-v2'`、平台、允许品类、K 和阈值。在 W/homepage_policy.py 的 freeze_homepage_policy 中首次执行绑定原图摘要、识别品类、规范化词表及其摘要。服务端与 Worker 拒绝伪造或中途变更。策略版本用于校验与历史展示，不保留旧执行分支。
- [ ] 在 A/models 统一判定 `_is_retired_homepage_task(self) -> bool`，只命中切换前同范围的旧首页研究任务。检查普通领取、续跑、验证码恢复、自动重试、上游续建研究和旧快照启动路径。新策略关闭期间禁止目标品类绕回旧流程。历史等待任务保留原记录，提供“用原图新建任务”，由用户主动发起，重新生成快照，不重放未决写入。
- [ ] 历史工作台只读已存结果。对旧版仅存特征的记录，保留原评分表用于展示，缺数据标记无法还原，不用新权重回算。复跑后提交 `feat: scope global selection to new V5 snapshots`。

### 任务 2　两排序互补和跨词去重

- [ ] 新建 W/tests/test_global_pool.py，覆盖 `test_balanced_overlap`、`test_fill_from_other_sort`、`test_prior_and_odd_gap`、`test_mx_unique`、`test_deterministic_replay`。运行 `"$PY" -m unittest -v test_global_pool test_homepage_shortlist`。
- [ ] 在 A/domain/global_pool.py 实现 `select_term(policy: dict, exposures: list, prior_picks: list) -> dict`。返回 picks、audit、counts、remaining。输入页先按封存排序、批次、位置排列。沿用 homepage_shortlist.text_score 的七项文字分及平台销量解析。按平台和标准商品 ID 去重，保留各次曝光的证据坐标。只将已入围者放入跨词去重集合，无效曝光不能阻挡后续有效曝光。
- [ ] 设本轮可选数为缺额和本词去重合格数的较小值 n。美客多全给默认页。SHEIN 用 P、T 表示剔除历史入围后的热门、高分商品集合。当 n 为 0 时直接保存该词的零新增及原因，不计算比例。若仍有后词继续搜索。
- [ ] 当 n 大于 0 时，热门配额为 `clamp(ceil((历史入围总数+n)/2)-历史热门数, max(0,n-len(T)), min(n,len(P)))`，高分页取得其余名额。先选热门，最多使用 `len(T)-高分页配额` 件重叠商品，遇到超限的重叠项继续扫描。高分页从余下集合选取。只有一页有商品时它可独取 50 件。顺序固定，不能由回执到达先后决定。
- [ ] 每轮页面排名补充总数为 `floor((历史入围总数+n)/5)-floor(历史入围总数/5)`，按本轮各排序名额比例分摊，先取整数，余数大者先得，平手热门优先。只差 1 件时，第 50 件按页面顺序补足，仍按相同硬条件和重叠限制筛选。各页余下名额按标题分降序，同分按展示位置、商品 ID。再按原展示顺序从剩余可用商品补充。零分不丢弃，记录来源。最终按原页位置封存，文字分不参与视觉排名。
- [ ] 断言满池两页均 20+5，美客多 40+10。热门仅 18 件且高分充足时为 18/32。热门 50 件、高分 25 件且后者全重合时仍为 25/25。跨词 36+14 时合计 40+10，49+1 保持 50 个唯一 ID。复跑后提交 `feat: balance shared quotas across verified homepage sorts`。

## 第二阶段　按页保存，按词入池

### 任务 3　把搜索与评分拆开

- [ ] 在 W/tests/test_homepage_flow.py、test_homepage_pool.py、test_ranked_rounds.py、test_mercado_homepage_selection.py 增加 `test_full_first_term`、`test_incomplete_sort_never_scores`、`test_fill_across_terms`、`test_exhausted_and_empty`。运行 `"$PY" -m unittest -v test_homepage_flow test_homepage_pool test_ranked_rounds test_mercado_homepage_selection`。
- [ ] 在 W/homepage_pool.py 拆分现有 seal_page 和 next_page_step。定义 `commit_term(db, scope, state, config, *, fence) -> dict`。每批证据沿用原回执表，页完成核验 home_complete 和页尾。词完成在同一 SQLite 事务中写入本词曝光、入围来源、去重理由、累计 ID、下一词与阶段。仅在提交成功后推进，重复同内容返回原回执，摘要不同则拒绝。当前词的键由公司、任务、快照、词表摘要、词序号和证据代次组成，租约单独校验。不同代次不能混用。
- [ ] 定义 `pool_stop(size: int, completed: int, total: int) -> str | None` 于 A/domain/global_pool.py。N=50 时优先返回 pool_full，已用完有效词时返回 terms_exhausted，否则继续。W/ranked_rounds.py 与美客多默认页路径均据此推进。N=0 且词耗尽进入“无可用候选”，保留每词排除原因，不启动视觉或空图库。
- [ ] Worker 原有词末交接依赖已完成图库。增加仅凭已确认词清单推进的分支，保留词级检查点，禁止未封池时调用图库、执行视觉、发送最终排名或要求人工提交首轮证据。入池满额后封存 `pool_digest=canonical_hash([policy,terms_digest,rounds,picks,stop_reason])`。rounds 仅包括已完成词的有序证据，不含后填的评分和回执，避免恢复时摘要漂移。清单含每个商品的首个入围词、排序、批次、位置、证据摘要和入围来源。
- [ ] 断言 50→只跑一词，36+14→两词，20+18+12→三词，8+10+9+6→四词实评 33。首词仅热门页有 50 件仍须完成高分页。每词只处理首页。复跑后提交 `feat: persist complete search terms before global scoring`。

### 任务 4　恢复只做未完成的部分

- [ ] 在 W/tests/test_ranked_sort_recovery.py、test_visual_batch.py、test_homepage_handoff.py 写 `test_second_term_browser_loss`、`test_stale_epoch_rejected`、`test_resume_after_43`、`test_expired_first_page`。运行 `"$PY" -m unittest -v test_ranked_sort_recovery test_visual_batch test_homepage_handoff`。
- [ ] W/ranked_pool.py 复用 ranked_state、ranked_rounds、ranked_items、ranked_exposures。持久化 term、sort、下一批号、已确认页摘要、累计 picks、pool_digest、score_cursor、elapsed、extension。各次写入先校验当前租约、任务、公司、快照和词表摘要。恢复按授权重新绑定新租约，旧租约回包拒绝。保护已完成页，不把所有词放在一次浏览器调用中。
- [ ] W/research_service.py 与 interactive_dispatcher.py 的进度判断纳入已核实排序页、已提交词数和已确认评分数，计数单调。只有打开标签、发出点击、取图预留、进程退出码 0 均不算完成。报错时显示词、排序、最后批号、已保存件数与可恢复动作。
- [ ] 浏览器调用超时先只读核对标签和原批回执。确认未产生回执且仍持有效租约时，只允许一次原步骤重试。交互工具不可用、权限不足、验证码或登录阻塞进入对应等待，严禁通过换词跳过。未知外部写入先对账。预算恢复沿用原任务增加 1800 秒，避免重复领取重复加时。
- [ ] W/shein_round_submit.py 的 observation 要检查所有使用过的词和排序，不能只查最后一页。保留原始时间和 24 小时有效期。冻结前证据过期只重取失效页，从最早受影响的词起按原顺序重算入围，其他有效页复用。冻结后缺失或过期先停止提交，已评分不得替换成新 ID。无法复核时明确等待重新建单，已确认入库不回滚。
- [ ] 断言第二词 Top Rated 中断恢复后，首词与第二词热门页采集次数均为 1。完成 43/50 后恢复只新增 7 个评分。迟到请求、缺失证据及未知入库均不会触发新商品写入。复跑后提交 `fix: resume verified pool checkpoints without repeating completed work`。

## 第三阶段　统一评分、排名与入库

### 任务 5　冻结 50 件以内的视觉队列，调整特征权重

- [ ] 在 W/tests/test_homepage_profiles.py、test_homepage_selection.py、test_visual_batch.py 添加 `test_structure_weights_sum_100`、`test_dress_structure_replay`、`test_coverage_and_hard_conflicts`、`test_no_gallery_before_all_verdicts`。运行 `"$PY" -m unittest -v test_homepage_profiles test_homepage_selection test_visual_batch`。
- [ ] 在 A/domain 中让 `score(profile, source, candidate, level, *, weights_version='legacy')` 按快照选择分值表，当前写入仅接受 structure-v2。归一化、硬性冲突、原图可评分权重 ≥70、候选可比权重 ≥原图可评分权重的 80% 均保留。分数按匹配权重除以原图可评分权重计算。使用精确比例判 75 分，展示才舍入。历史读取显式传原版本。现有未参与本策略的调用方继续使用原分值表，新增关键字参数默认指向原表。

| 品类 | 结构 82 分 | 细节 18 分 |
|---|---|---|
| 单件裙 | 裙型 16、松紧 10、领型 15、裙长 15、袖长 6、袖型 4、开合 10、腰线 6 | 纹理 5、镂空 3、腰带 4、图案 2、装饰 1、风格 3 |
| 裤装套装 | 上衣轮廓 16、领型 10、袖长 10、腰线 11、裤型 20、裤长 15 | 纹理 8、图案 5、风格 5 |
| 裙装套装 | 上衣轮廓 16、领型 10、袖长 10、腰线 11、裙型 20、裙长 15 | 纹理 8、图案 5、风格 5 |

套装权重为此次建议值，尚未实测。件数、上下装组成和长短裤区分仍走原硬校验。短裤与长裤共用裤装表。不能用提高权重把硬拒或待复核改成通过。

- [ ] W/homepage_pool.py、ranked_pool.py、visual_batch.py 只从冻结 picks 按稳定顺序派发，不再用当前 query_index 过滤评分队列。优先使用有归属证明的本地候选图，缺图仅按原绑定补取。以任务、pool_digest、商品 ID、图片摘要校验每次保存。明确不可用可计入已处理，工具超时和缺少回执保持待处理。
- [ ] 验证 #865 已保存的四条特征在新权重下为 82、82、78、74。仅作权重回放，旧任务仍显示 74、74、70、69。新首词 50 件与旧首词 20 件并不等同，未评分的图片不得虚构结论。以合成样本覆盖新权重下品类错、关键长度错、套装缺件、低覆盖率和第 50 件最高分。复跑后提交 `feat: score the frozen pool with structural garment weights`。

### 任务 6　统一排名、证据提交和回执递补

- [ ] 在 W/tests/test_global_pool.py、test_homepage_handoff.py、test_ranked_gallery.py 与 A/tests/test_homepage_selection_odoo.py、test_ranked_gallery.py 添加 `test_last_term_first_place`、`test_early_full_reserve`、`test_invalid_pool_proof`、`test_reconcile_before_replace`、`test_no_false_completion`。运行 `"$PY" -m unittest -v test_global_pool test_homepage_handoff test_ranked_gallery test_shein_round_submit` 和任务 1 的隔离 Odoo 命令。
- [ ] 在 A/domain/global_pool.py 实现 `rank(rows: list) -> dict`，返回 regular_ids、reserve_ids 和 order。所有入围商品须有唯一最终结论。合格且 ≥75 分先录取，其余通过硬校验的有分商品进入递补。两组内部统一复用 homepage_selection.rank_key，依次按视觉分降序、可比权重降序、销量下界降序、全任务首次有效出现顺序、商品 ID。搜索词序号不能排在分数之前，文字分不再加权。
- [ ] 在 W/homepage_pool.py 的 decorate_result 保留每词证据、来源和原始候选 ID，顶层 order 直接取全局排序。W/homepage_gallery.py 的 checkpoint 依据 pool_stop 判 final。W/homepage_submit.py、shein_round_submit.py、research_return_bridge.py 只在全池评分完毕时自动提交最终清单，绑定 pool_digest 和评分摘要，重试复用同一逻辑提交键。未满且还有词时只落本地检查点，不创建空图库回合。
- [ ] 在 A/domain/homepage_selection.py 的 valid_manifest、check_proof、can_finish 和 A/models/library.py 同步移除每词 20 件、按词拼接入选顺序、用完全部词才递补三条旧假设。后端用封存词表前缀、页证据、销量和特征独立重算名额、入围、分数、顺序及结束原因。校验每个前缀只有缺额时才能出现下一词。缺页、超额、替换摘要、重复 ID、跳词、漏评分、越序录取一律拒绝。
- [ ] 保留 ranked_gallery.route 和服务端 valid_slot 的逐件顺序约束。先对账，再处理下一件。已确认回执按任务＋平台＋商品 ID 去重并校验图库记录。明确失败按原有单件重试上限处理，用尽后留痕并顺延。未知状态等待原回执，不重复写。成功 K 件即停，后续候选不打开详情。

| 测试输入 | 预期 |
|---|---|
| 第一词 50 件，其余词未执行，分数 74、72、61，其他均硬拒，K=3 | 递补 3 件，未执行词不阻止结算 |
| 第一词 36 件，第二词 14 件，最高分在第二词 | 第二词最高分排第一，全部 50 件有结论后才能入库 |
| 第一名写入超时，回执随后到达 | 先对账，只记录一次成功，不多录 |
| 常规 1 件、低分有效 4 件，第二名图库确认失败且重试耗尽，K=3 | 常规 1、递补 2、失败跳过 1，实际成功 3 |
| 候选用尽，0 < 已确认 < K 且无未决写入 | 明确显示部分完成、缺额及原因，不标满额 |
| 全硬拒、无有效证据或图库全失败 | 0 件等待，分别提示原因，不自动触发新搜索 |

- [ ] 复跑并确认 Odoo 和 Worker 对同一清单的分数、顺序、来源和成功件数一致。提交 `feat: verify global ranking and fill confirmed gallery slots`。

## 第四阶段　工作台与回归

### 任务 7　看得见当前进度和失败位置

- [ ] 在 W/tests/homepage_selection.test.cjs、shein_ranked_workbench.test.cjs 和 A/tests/test_homepage_selection_odoo.py 增加 `test_global_progress`、`test_partial_and_unknown_receipts`、`test_history_view`。运行 `node --test "$W"/tests/homepage_selection.test.cjs "$W"/tests/shein_ranked_workbench.test.cjs` 和任务 1 的隔离 Odoo 命令。
- [ ] 扩展 W/ranked_pool.py 的 ranking_progress、A/domain/homepage_selection.py 的 valid_progress 和 valid_counts、A/models/workbench.py 的详情及 workbench_homepage_decisions。区分曝光、唯一合格、已入围、已评、不可用、硬拒、待复核、常规合格和真实回执。可分页查看全部 50 件、命中字段、排序来源、得分、名次和未入选原因。
- [ ] 更新 A/static/src 下三个工作台文件。采集阶段展示“第 2 词 · Top Rated · 热门页已保存 · 累计入围 36/50”。封池后展示“已处理 43/50 · 已评分 42 · 图片不可用 1”。词用尽只有 33 件时使用 33 作评分分母。入库显示“实际入库 2/3 · 常规 1 · 递补 1 · 待确认 0”。未执行词显示“候选已满，未搜索”。恢复按钮只对允许恢复的新任务显示。
- [ ] 验证历史 #865 只读样本显示旧分与原回执，跨公司查询拒绝。复跑后提交 `feat: separate candidate scoring and confirmed imports in workbench`。

## 第五阶段　发布准备、部署和真实验收

### 任务 8　隔离回归与发布准入

- [ ] 先在 W/tests/test_global_pool.py 加入跨页生成用例，在 W/tests/test_homepage_flow.py 加入故障回放，补齐失败场景再运行全部回归。

- [ ] 在上述测试中替换只对旧执行流程成立的“每词上限 20、禁止借位、逐词入库”断言，保留其历史展示样本。增加固定种子组合测试，枚举两个排序 0、1、18、25、32、50、80 件，覆盖无交集、部分交集、包含和全相同。断言 `len(set(ids)) == len(ids) == min(50, 唯一可用总数)`。每个满池按来源合计 40+10。轮次重放后清单摘要相同。
- [ ] 模拟历史故障。首词 5 批后读页失败只保存批次。跨词读到 510 次曝光最多入围 50 件。第 43 件触发预算只暂停。图库完成 3/4 后换租约仅对账并处理剩余项。确认没有空排名成功、跨租约重复写入、旧证据篡改或无新进度反复派发。
- [ ] 在隔离环境串行运行下列命令，依赖的两个浏览器测试共用调试端口。确认本机升级脚本用独立临时 PostgreSQL、独立 socket、空白库和当前 R 的旧插件目录，先安装再升级。该脚本为本机文件，缺失时用 deploy/mercado/tests/run_optimization_odoo.py 派生临时双阶段测试，禁止连接正式库。

```bash
set -e
git diff --check
"$PY" -m unittest discover -s "$W/tests" -p 'test_*.py'
node --test "$W"/tests/*.test.cjs
"$PY" deploy/mercado/tests/run_optimization_odoo.py --http --browser
"$PY" .superpowers/sdd/2026-12-19-mercado-v5-release/upgrade.py --http --browser
```

- [ ] 更新 deploy/mercado/docs/homepage-visual-selection-release.md，记录旧版、新版、用例数、退出码、未覆盖项、开关表及回退步骤。全部通过再提交 `docs: record global pool release gates and recovery procedure`。未获部署授权时在此交付代码和测报。

### 任务 9　切换本地 19.0 与正式运行环境

以下为将来获准部署后的步骤。执行[发布手册](../../../deploy/mercado/docs/shein-four-search-groups-release.md)中 D1、D2、D4、D5、D6 的服务操作和身份校验，结合[现有运行说明](../../../deploy/mercado/docs/homepage-visual-selection-release.md)的在途任务排查。沿用现有 V5 设置，不执行首次启用的 D7/D8，也不自动推送远端。

- [ ] 确认两树干净、候选提交已通过隔离升级、新版本可快进。核对正式库目标为 db_target.CLOUD 下的 mercado，原服务工作目录为 R。记录模块状态、启动服务清单、实际开关和回退提交。遵守不做数据库或 SQLite 备份的要求，不清表、不迁移旧任务状态、不删 COS。
- [ ] 暂停受影响的新提交和自动领取。核查排队、有效租约、待处理上游任务、已派发请求、未知写入与本机未完成账本。先让在途业务安全结束或对账。存在无法确认的结果时暂停切换，不擅自取消或改状态。历史失效记录须核实与当前执行无关。仅停止已核实的研究 Worker 和 Web。
- [ ] 按下列核心命令快进并升级。OLD 和 NEW 在停止服务前核定，升级前复核身份和空闲状态。在同一终端保留变量。禁止强制重置或覆盖其他人的提交。

```bash
# 停服前，在开发树锁定版本
set -e
OLD=$(git -C "$R" rev-parse HEAD)
NEW=$(git rev-parse HEAD)
test -z "$(git status --porcelain)"
test -z "$(git -C "$R" status --porcelain)"
test "$(git -C "$R" branch --show-current)" = 19.0
git merge-base --is-ancestor "$OLD" "$NEW"
```

```bash
# 完成维护、停服、数据库身份和空闲检查后
set -e
test -z "$(git -C "$R" status --porcelain)"
test "$(git -C "$R" branch --show-current)" = 19.0
test "$(git -C "$R" rev-parse HEAD)" = "$OLD"
git -C "$R" merge --ff-only "$NEW"
test "$(git -C "$R" rev-parse HEAD)" = "$NEW"
(cd "$R" && .venv/bin/python odoo-bin -c .local/odoo.conf -d mercado \
  -u meli_optimization --stop-after-init --no-http --max-cron-threads=0)
```

- [ ] 升级退出 0 且模块 installed 后，先启动 Web。核对健康接口、登录页、历史详情、前端资源和普通任务入口。再恢复研究服务，检查进程目录、心跳、V5、自动提交、平台排序识别能力。原 `SHEIN_FOUR_GROUP_SNAPSHOTS=all`、`SHEIN_AUTO_ROUND_SUBMIT=v5`、`OPTIMIZATION_RESEARCH_SCOPED=1` 保持。仅在扩展能力确实不匹配时提示处理。
- [ ] 参数前缀为 `meli_optimization.homepage_visual_`。保持 `batch=1`，设置 `shortlist=global-pool-v2`。对未验证品类用服务端入口控制，不能只关 shortlist 导致回到旧逻辑。新建目标快照必须有显式的候选池配置。若只有在商品事实阶段才能辨认目标品类，识别后先核验所封存的品类许可，未开放则明确等待，禁止静默降级。运行开关只作用于新快照，已创建的新任务仍按快照恢复。

### 任务 10　用户恢复验收后才启动的真实任务

只用已获授权且能确认品类的样本创建普通新快照，`card_only_acceptance=False`。不启动旧策略对照任务，不恢复、替换或重跑 #862。旧 #865 仅用于历史结果对照。用原图重新创建的每个测试都必须核验新策略，不能把旧任务的通过结果当作本版验收。

| 批次 | 受控测试及通过后的开放范围 | 核对内容 |
|---|---|---|
| 1 | SHEIN 单件裙 K=1、K=3，均通过后 shein=dress | 双首页都完成。第一词满 50 时第二词调用为零。K=3 逐件核对回执 |
| 2 | SHEIN 上衣＋长裤、上衣＋半身裙各 K=2，通过后 shein=apparel，profiles=pants_set.v1,skirt_set.v1 | 可优先核实快照 #409、#416 原图。检查件数与下装类型，短裤不作为额外实测前置条件 |
| 3 | 美客多单件裙、裤装套装、裙装套装各 K=3 | 西语默认排序，先启用 mx=dress.v1，再按通过的品类逐一加入名单 |

- [ ] 仅为验收快照在同一事务内临时开启对应策略，快照写入后恢复此前开关再提交。已有业务任务优先，不抢用同一个浏览器。每批通过再扩围。若未命中跨词补池或低分递补，在报告中单列隔离验证和线上未覆盖场景，不额外创建未授权任务。
- [ ] 单件上衣、单件下装不做真实测试。短裤套装按用户提出的长裤替代样本处理，保留短裤离线用例并注明裤长识别线上未测。
- [ ] 每单登记平台、品类、快照、任务、K、有效词数、实际执行词数、每页曝光和唯一数、每词新增与累计、文字与页面来源、处理数、硬拒、待复核、不可用、常规和递补回执数、缺额及停止原因。实际入库数必须等于去重后的有效图库回执数，不能超过 K。候选足够且图库可确认成功时必须满 K。
- [ ] 从任务创建到终态分别记录首次排队和准备、搜索、评分、提交、等待与重新领取、图库耗时，避免重复计时。以 #865 的 90 分 58 秒、6 个首页、60 条评分作历史参考。仅比较同类同 K 的实测值。首词满池能减少页面数，不能根据历史 20 件直接预言新 50 件的分数或总时长。
- [ ] 重复入库、未评完进图库、漏掉合法递补、错误归属、零回执成功、超额、恢复后候选漂移或证据失效仍放行均暂停相关新入口，先对账。配置故障恢复上一次已确认的品类名单。尚未写入新格式且通过兼容性检查时可按手册 R3 用逆向提交回退。已有新格式数据时保持新格式可读，发布修复，不将旧程序指向不兼容的任务。
- [ ] 交付记录写清实际启用范围、暂停范围和遗留问题。上线后 5 分钟、30 分钟及下一业务日复查未决写入、重复率、未满额率、各阶段耗时和租约异常，样本不足单列。按授权范围决定是否同步远端。

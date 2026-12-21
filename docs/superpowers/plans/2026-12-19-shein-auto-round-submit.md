# SHEIN V5 首页证据自动提交 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 Worker 确认首页轮次结束后直接提交已验证的证据，消除额外的 Codex 提交指令，分段测量实际耗时。

**Architecture:** 在现有 Python 研究服务的返回桥内同步处理。复用现有提交、回执对账、图库和下一轮入口。保持扩展消息、Odoo 数据模型和 V5 词表不变。

**Tech Stack:** Python 3、SQLite、Odoo 19、Unix socket、macOS launchd、unittest。

**Spec:** [首页证据自动提交设计](../specs/2026-12-19-shein-auto-round-submit.md) · [现有 V5 发布手册](../../../deploy/mercado/docs/shein-four-search-groups-release.md)

## Global Constraints

- 基准提交 `f9976aea5`。按五阶段在独立开发工作树实施。代码路径以下均相对 `deploy/mercado/optimization_worker/`，命令从仓库根目录运行。按函数定位，行号以基准提交为准。
- 新开关 `SHEIN_AUTO_ROUND_SUBMIT` 仅接受 `v5` 与 `off`，缺省或非法均关闭。只有新绑定且已验证的 SHEIN US V5 完整首页逐轮任务可用。原 `SHEIN_FOUR_GROUP_SNAPSHOTS=all`、评分名单、批量与排序保持原值。
- 每轮只允许一个有效提交结果。重复读取回执可以多次，不能新增一套外部上传键。未知结果不得改为成功、重开任务、切换搜索词或直接重传。
- 不绕过页面验证、图片来源校验、预算、授权、作用域或租约。禁止直接写正式数据库修复状态。禁止备份数据库和 SQLite，禁止旧策略正式对照任务。
- 不改变现有进度百分比、任务状态定义、Chrome 扩展、Odoo 模块或其他平台。若实现超出此范围，重新评估部署范围。

## Review Focus

1. `search_term_save` 直接返回轮次结束时，扩展的批次确认仍需完整返回。由阶段二和四验证。
2. 末词空结果和中途空结果必须区分，且非空轮次不能因达到 K 提前终结。由阶段二验证。
3. 上传成功后进程退出、回执丢失、两个调用竞争或迟到的旧指令不得重复入库。由阶段三验证。
4. 重领后绑定变化、证据过期、登录或验证码阻断不得借自动模式跳过校验。由阶段一和三验证。
5. 三排序只完成一个排序、视觉批次未完成或排名未冻结时不能提交。由阶段二和四验证。

---

## 准备与文件分工

`research_launchd.py` 传递开关。`collector_cli.py` 在首次计划绑定时登记能力并维护已存在的提交意图。新文件 `shein_round_submit.py` 集中处理适用性、状态转换和回执解释。`research_return_bridge.py` 持有受限操作和租约检查。`research_service.py` 处理失联对账。`interactive_dispatcher.py` 和 `research_bridge_socket.py` 处理执行器指令和日志。其余代码优先复用。

```bash
export W=deploy/mercado/optimization_worker
export P="$PWD/.venv/bin/python"
export PYTHONPATH="$PWD/deploy/mercado:$PWD/$W/tests" PYTHONDONTWRITEBYTECODE=1
git status -sb
git merge-base --is-ancestor f9976aea5 HEAD
"$P" -m unittest test_shein_group_rollout test_direct_collection_submit test_ranked_gallery
```

基线实跑 16 项通过，其中套接字测试需允许绑定临时 Unix socket。若生产分支已前进，先以最新 `19.0` 复核涉及函数和测试。以下每阶段先跑新增测试记录预期失败，完成后重跑同一命令要求全部通过。每次提交仅暂存列明文件，执行 `git diff --cached --check` 和 `git diff --cached --stat`。

### 阶段一　限定哪些任务可以自动提交

**文件**　新增 `shein_round_submit.py`、`tests/test_shein_round_submit.py`。修改 `research_launchd.py` 的环境构建、plist 和启动日志，`collector_cli.py:201–231` 的 `bind_plan`，`tests/test_research_launchd.py`。

**接口**　`auto_round_scope() -> str`，`eligible_round(record: dict, claim: dict, *, scoped: bool) -> bool`。只读取已验证的本地状态，禁止调用方传入启用标志。

- [ ] 1.1 用 `tests/test_shein_four_groups.py` 的 `v5case` 生成真实词表。在 `test_new_scoped_v5_only` 断言仅新绑定、开关 v5、scoped 账本、V5 校验通过且符合设计范围返回 True。`test_gate_does_not_retrofit` 断言历史绑定、开关 off、缺失、拼写错误、V4、Mercado 和 progress_only 均不自动提交。`test_invalid_binding_rejected` 断言伪造摘要、公司、快照或请求错配直接拒绝，不能降级为旧提交。
- [ ] 1.2 运行 `"$P" -m unittest test_shein_round_submit test_research_launchd`，预期新接口缺失或开关未透传。
- [ ] 1.3 在 `research_launchd.py` 仿照 `four_group_scope` 实现独立开关，只在 scoped 服务传递。校验生成的 plist、实际子进程环境及启动日志一致。只记录枚举值。
- [ ] 1.4 首次 `bind_plan` 写入时在同一宿主记录增加 `auto_round_version=1`，与 `collector_plan` 平级，不参与旧计划摘要。恢复旧请求不得补标记。重领只在原授权恢复逻辑核实来源后继承能力，绝不复制旧租约的提交权。每次新触发仍核对开关、`verify_binding` 和当前租约。关闭开关后已经发生的上传仍须对账。
- [ ] 1.5 重跑 1.2 和 `test_shein_group_rollout`。确认旧词表摘要不变，提交 `feat: scope automatic round submission to newly bound SHEIN V5 plans`。

### 阶段二　收到轮次结束后直接提交

**文件**　修改 `research_return_bridge.py:489–550,793–861,1280–1325`、`shein_round_submit.py`、`tests/test_shein_round_submit.py`。参考 `homepage_gallery.checkpoint`、`card_only.next_round`、`visual_v3_finalize.prepare_stage`、`candidate_image_upload.finish`。

**接口**　将现有搜索处理拆成 `search_step(c, data) -> dict` 和外层 `direct_search(c, data) -> dict`。新增 `maybe_submit_round(c: dict, step: dict) -> dict`，`classify_round(record: dict, index: int) -> str`。保持桥接响应 `{"accepted":true,"step":{...}}`，仅自动路径在原 step 中增加 `round_submission`。

- [ ] 2.1 在 `test_inline_submit` 中记录调用顺序，断言搜索事务提交、释放连接、校验租约、提交、返回搜索响应依次发生，执行器没有发出 `submit_staged`。`test_terminal_packet_keeps_receipt` 断言原 `receipt`、`term_id`、`confirmed`、`terminal`、诊断和索引逐字段相等。`test_no_premature_submit` 覆盖 search、visual、visual_batch、awaiting_term、interrupted、paused、未冻结排名和登录阻断，提交次数为 0。
- [ ] 2.2 运行 `"$P" -m unittest test_shein_round_submit test_direct_collection_submit test_card_only test_ranked_gallery`，预期自动提交计数为 0 或缺少新字段。
- [ ] 2.3 外层只消费内部 `search_step` 的结果。覆盖 `search_next`、连续采集的 `search_term_save` 及合法断点恢复。若原结果不是 `round_end`，原样返回。禁止把未完成的 pending、旧分片回放或任意客户端参数当作轮次结束。检查当前查询索引与已提交的账本匹配。排名模式复用冻结池校验，禁止把排序索引当作词索引。
- [ ] 2.4 释放搜索连接后，重新读取宿主和 claim。先实现阶段三定义的 `reserve_round` 基础登记和唯一占用，登记失败不得写入。阶段三再补故障恢复和竞争测试。直接调用同一套 `require_live_guard()`、`renew(c)` 和内部 `submit_staged(c, {"observed_at": observed_at})`。内部调用不会经过 `ReturnBridge.call` 的写保护，必须显式执行。复用 `prepare_stage → submit → import_evidence → reconcile_evidence`，保持原图核验、5 MiB 上限、首图对账、空轮 `finish_round` 和进度发布。不能预调有副作用的 `homepage_gallery.checkpoint` 两次。不得在搜索事务内发网络请求。
- [ ] 2.5 重新读宿主，按下表返回。保留原 `stage=round_end` 和批次回执。`accepted=true` 只代表原搜索步骤已确认。提交结果必须看新增字段，不能用候选数或 `finish` 返回值猜测。原手动路径没有新增字段。
- [ ] 2.6 `test_round_outcomes` 按表逐项断言。额外覆盖 K=1 已达标但仍待图库、第一词空第二词命中、末词全空、前轮有图本轮无新增。重跑 2.2，通过后提交 `feat: submit verified SHEIN evidence inline at round end`。本阶段保持开关关闭。

| 提交后权威状态 | `step.round_submission` | 下一步 |
|---|---|---|
| `candidate_images_pending`，当前轮证据已确认 | `gallery` | 读取 `binding_status.gallery_step`。包括需要 finish、对账或导入的步骤 |
| `prepared` 且 `completed_homepage_gallery.homepage_round.index` 等于本轮并且非末轮 | `continue` | 下一次 `search_next` 用现有逻辑推进一次 |
| `resolved`，已核实本请求封存结果 | `complete` | 停止本次执行，不再查询已结束的租约 |
| `collector_upload_unknown` 或仍需对账 | `reconcile` | 停止新增写操作，由原 Worker 核对 |
| 本轮未被接受且校验失败 | `blocked` | 保留错误分类，终止本次推进。租约已失效时沿用拒绝响应，不签发成功回执 |

### 阶段三　防重复、断线恢复和对账

**文件**　修改 `shein_round_submit.py`、`research_return_bridge.py`、`collector_cli.py:234–429`、`research_service.py:223–255,538–552`，按需修改 `prepared_search_recovery.py` 的已授权恢复分支。新增 `tests/test_shein_round_recovery.py`。

**接口**　`reserve_round(store, request_id: str, claim: dict, step: dict, observed_at: str) -> dict`。沿用 `settle_interrupted_upload(store, client, journal, request) -> bool`，不新增 Odoo 接口。

- [ ] 3.1 写 `test_concurrent_submit_once`、`test_late_manual_submit`、`test_resume_after_each_boundary`。两个独立 SQLite 连接竞争同一轮，断言只有一个调用者能建立上传意图。模拟晚到手动指令，断言下一词上传次数仍为 0。分别在登记前、登记后、上传后未保存回执、已保存回执未核对、图库待处理和末轮已封存时中断，恢复后每轮有效证据仅一份。
- [ ] 3.2 写 `test_stale_claim_cannot_write` 和 `test_original_observation_time`。旧 epoch、被取消、过期、不同公司或不同快照都不得写入。超过 24 小时、未来、无时区或来源无法核实的观察时间必须拒绝。运行 `"$P" -m unittest test_shein_round_recovery test_prepared_search_recovery test_research_service`，预期缺登记逻辑或重复调用。
- [ ] 3.3 在宿主记录中以 `(request_id, plan_digest, lease_epoch, query_index)` 区分本地轮次，保存最小元数据、原始 UTC 观察时间和确认结果。时间取本轮首次实时核验完成时刻，必须在首次返回前持久化。仅凭重播或旧账本无法确定原始时间时停止自动提交，不能用重试时间替换。保留旧时间窗口检查。一次最多四组。
- [ ] 3.4 在宿主的短写事务中重读作用域和状态，再登记本轮。自动和旧入口共享同一个提交检查。对已接管的自动计划，拒绝执行器直接发来的 `submit_staged`，包括下一轮已开始时的迟到请求。关闭开关前先排空已接管的请求。若紧急关闭后仍有此类请求，仅允许对账和处理已确认图库，未提交轮次保留等待，由同一兼容版本核实后恢复，不得默默切回手动提交。上传前在 `import_evidence` 原有写入 `collector_upload_unknown` 的同一事务内核对登记索引和实际 `homepage_round.index`。有未决意图时不得新建。外部上传键仍为非末轮 `homepage-round-<index>`、末轮空串。禁止另起写入线程或持有登记事务等待上传。
- [ ] 3.5 同一请求重入先读现有权威状态。登记后但尚无上传意图时，核实上一执行已退出、当前租约仍有效，才可接续原登记。已上传或状态未知时复用 `settle_interrupted_upload` 和 `lookup_receipt`，比对请求、摘要、原证据和回执。不确定时保留未知状态并说明原因。临时故障沿用现有退避，禁止循环重投。对账后检查空轮是否还需 `finish_round`，防止空结果卡在图库阶段。
- [ ] 3.6 旧 epoch 的未知写入必须先沿原授权流程核实。新 epoch 只恢复已验证进度，禁止挪用旧请求令牌或重新上传已确认的轮次。判定失败时保留已有成功批次，禁止自动回退到旧提交。重跑 3.2 和阶段二测试，提交 `fix: reconcile interrupted SHEIN round submissions before resuming`。

### 阶段四　更新执行器指令和分段计时

**文件**　修改 `interactive_dispatcher.py:164–202,900–946`、`research_return_bridge.py`、`research_bridge_socket.py:53–91`、`RESEARCH_BRIDGE.md`、`tests/test_interactive_dispatcher.py`、`tests/test_research_bridge_socket.py`。按需扩充 `research_bridge_protocol.py` 的回执白名单。新增 `tests/test_shein_round_integration.py`。

**接口**　`step.round_submission` 仅接受阶段二表中五值。复用 `invocation_telemetry`，给桥增加可选的进程内回调 `on_round_event(index: int, event: str) -> None`。计时用同一调用内的单调时钟差，跨进程分别报告。日志不包含商品链接、图片、令牌或提交正文。

- [ ] 4.1 写 `test_step_controls_dispatch` 和 `test_socket_preserves_terminal_receipt`。用实际 Unix socket 走客户端 `send`、服务端 `handle_message` 和真实返回桥。断言识别新字段、保留原回执、拒绝伪造新字段输入、无新字段仍按旧协议。运行 `"$P" -m unittest test_shein_round_integration test_interactive_dispatcher test_research_bridge_socket test_research_bridge_protocol`，预期自动结果缺失或提示词仍无条件要求再次提交。
- [ ] 4.2 同时修改普通首页和完整首页提示。收到自动回执先遵守扩展既有批次确认规则，再按结果分流。没有新字段的旧计划才继续手动提交。未知或非法回执停下核对。socket 超时后先查状态，严禁直接重发。保持旧版 `submit_staged` 的顶层 `complete=true` 约定，不与新字段混用。
- [ ] 4.3 增加 `round_ready`、`submit_start`、`upload_start`、`receipt_confirmed`、`round_outcome` 事件。`round_ready` 位于搜索事务退出后，`submit_start` 位于自动处理入口、首次额外校验之前。`receipt_confirmed` 在回执核实后记录。分列触发等待、校验准备、上传核对、后续图库及端到端时间。若回执未知，记未知，禁止写成 0 秒。不得只依赖 socket 返回后的事件。日志失败不能触发二次提交。
- [ ] 4.4 `test_853_shape` 模拟 4 词、首词命中 K=1、7 张原图，用真实账本和模拟外部服务，断言一条搜索调用内提交、1 次有效证据上传、1 条完整图库、其余 3 组 early_stop。`test_all_empty` 覆盖 4 词无候选。`test_ranked_not_frozen` 覆盖三排序和批量视觉。`test_slow_receipt` 注入延迟，断言迟延归属上传，不能计作触发等待。`test_closed_gate` 复核旧路径仍能完成。测试使用隔离临时目录，不写正式库。
- [ ] 4.5 重跑 4.1 及下列全量命令，要求零失败、无新增跳过、无未解释的挂起。重新验证任务 #853 的历史封存词表可只读读取。执行整分支审查，提交 `test: verify SHEIN automatic handoff and report stage latency`。

```bash
"$P" -m unittest discover -s "$W/tests" -p 'test_*.py'
node --test "$W"/tests/*.test.cjs
git diff --check
git diff --stat f9976aea5...HEAD
```

### 阶段五　正式部署、首单验收与回滚

**文件**　新增 `deploy/mercado/docs/shein-auto-round-submit-release.md`。运维配置仅涉及 `~/Library/LaunchAgents/local.odoo.optimization-research-host.plist`。验收记录另放工作树的 `.superpowers/sdd/2026-12-19-shein-auto-round-submit/acceptance.md`，只写脱敏信息。

- [ ] 5.1 将本阶段整理成发布手册，连同本计划和设计稿一起纳入版本控制，参照 V5 手册复用只读身份核验、队列排空和服务配置原子替换。用临时 plist 跑开关写入、关闭、非法值和配置差异测试，只允许目标键变化。提交 `docs: document SHEIN automatic submission release and rollback`。
- [ ] 5.2 核对发布环境。正式分支与开发工作树均干净，`OLD` 是 `NEW` 的祖先。远端无未集成变动。只允许已审阅的研究 Worker、测试及文档差异。记录原提交号、原开关是否存在、进程和 plist 校验值。若有意外差异，先解决再发布。

```bash
set -eu
R=/Users/hugo_1/Workspace/PythonProject/odoo
LABEL=local.odoo.optimization-research-host
DOMAIN="gui/$(id -u)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
NEW=$(git rev-parse HEAD)
OLD=$(git -C "$R" rev-parse HEAD)
test "$(git -C "$R" branch --show-current)" = 19.0
test -z "$(git status --porcelain)"
test -z "$(git -C "$R" status --porcelain)"
git fetch origin 19.0
git merge-base --is-ancestor "$OLD" "$NEW"
git merge-base --is-ancestor origin/19.0 "$NEW"
git diff --check "$OLD" "$NEW"
git diff --name-only "$OLD" "$NEW"
plutil -lint "$PLIST"
launchctl print "$DOMAIN/$LABEL" | grep -E 'state = running|working directory =|pid =|SHEIN_|OPTIMIZATION_RESEARCH_SCOPED'
curl -fsS http://127.0.0.1:8069/web/health
```

- [ ] 5.3 仅暂停研究新任务入口并等待在途任务完成。用既有数据库身份校验及只读查询复核当前领取、待处理外部请求、Worker 未完成 runs、宿主未退休 requests 和图库写入。不能把旧发布的异常名单直接用作本次豁免。未核实请求、活动写入、授权不符或新任务进入时中止切换。只留存研究服务 plist 和版本号，权限 600，不备份数据库。
- [ ] 5.4 预先在同目录临时 plist 中设置 `EnvironmentVariables.SHEIN_AUTO_ROUND_SUBMIT=v5`，使用 `plistlib` 读取原文件、比较除目标键外其余内容完全相同，`plutil -lint` 通过再原子替换。先 `launchctl bootout "$DOMAIN/$LABEL"`，确认原 PID 退出，再次核实空闲，执行 `git -C "$R" merge --ff-only "$NEW"`。核对 HEAD 后安装已校验配置，执行 `launchctl bootstrap "$DOMAIN" "$PLIST"`。如果停服后快进失败且文件未改，立即恢复原服务。其他中断按 5.8 恢复。
- [ ] 5.5 检查新 PID、正确工作目录、scoped=1、进程内开关 v5、V5 词表 all、原排名参数、Chrome/视觉/回传能力和 Web 健康。只要差异仍限于本计划，就无需升级正式数据库、重启 Odoo、刷新前端资源或重载扩展。
- [ ] 5.6 使用同公司已核实源图和明确人群、款式，创建一条新 SHEIN US 独立采集，目标 1 件，销量下限 100，沿用普通单排序。只点击一次启动。核对快照、词表和本轮摘要，追踪实际搜索、去重、视觉、自动提交、图库和工作台。记录每轮的真实触发路径和时间，验证没有额外 `submit_staged` 工具调用。若无结果，可验证末轮收尾，但须将非空图库路径标为未实测。
- [ ] 5.7 验收标准为同一搜索调用触发、无跨租约写入、无重复图库、无漏图、工作台与账本一致。建议健康环境下 `round_ready → submit_start` 不超过 1 秒，另报 `submit_start → receipt_confirmed` 及整单时间。检查是否将延迟移至搜索响应。若未达标，先分段定位，不提前承诺节省 426 秒。通过后按发布授权正常推送 `git -C "$R" push origin refs/heads/19.0:refs/heads/19.0`，用 `git ls-remote origin refs/heads/19.0` 核对与 `NEW` 相等。禁止强推。
- [ ] 5.8 若重复写入、错归属、越权、错误提前结束或连续超时，立即暂停受影响入口，隔离异常请求。核实原上传回执，排空安全任务后将开关设为 `off`，仅重启研究服务，核对新任务沿用原提交指令。保留支持新状态的代码处理未决请求，不清空账本、不删除图片、不回退 V5 词表。服务无法启动时先恢复原 plist。仅在确认无新状态依赖且兼容性通过后，以审阅过的逆向提交回退代码。
- [ ] 5.9 建议在发布后 5 分钟、30 分钟及下一业务日复核错误率、分段时延、续租和重复入库。累计至少 20 个有效轮次后报告中位数和 P95，按排序及候选数量分组。只有单个样本时报告实测，禁止推算整体收益。

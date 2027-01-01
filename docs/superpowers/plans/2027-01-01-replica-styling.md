# 爆款复刻三种生成模式 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 手动复刻和自动巡检共用严格复刻、智能穿搭、智能造型，依据爆款图库选搭配，在审批前验证商品、构图和组内一致性。

**Architecture:** 在现有 `selection_version=2` 冻结计划中记录模式和规则版本。智能模式通过一条关联计划的内部记录完成整组观察、搭配决策与组内复核，继续每张构图只建一个 `image.generate`。严格复刻不依赖新服务，历史数据不重写。

**Tech Stack:** Odoo 19.0、PostgreSQL、Python、现有 Codex 图像宿主、Owl、Node test runner。沿用现有图片与视觉读取能力，不新增第三方服务。

**Spec:** [三种模式、图库样例及搭配决策表](../specs/2027-01-01-replica-styling-design.md)

## Global Constraints

- 基线 `e5c4fd2ba`。只对功能启用店铺的新请求提供智能模式，旧调用和旧计划兼容。禁止按运行时最新设置解释已冻结计划。
- `styling_mode` 只允许 `strict|coordinate|restyle`，不复用巡检触发类型 `run.mode` 或绑定来源 `selection.mode`。新界面默认 `coordinate`。未启用只允许 `strict`。
- 保留现有 `length_policy=source-v1`、同色依据、图库权限、来源顺序、每图任务数、审批和发布前复核。首期所有智能计划须人工审批，不改巡检或自动发布开关。
- 穿搭决定仅使用可验证的图像事实和枚举。不得把图库标题、OCR、用户自由文本当成提示词，不存面部特征向量，不评分肤色。严格复刻走原提示词及原质检。
- 在当前图片服务能力和输入张数限制内执行。每图最多三次候选，搭配纠正至多一次且不得额外增加总预算。网络重放不重复扣次数，结果未知时走原核对流程。

## Review Focus

1. 老客户端修改已启用智能模式的策略，缺字段必须保留值，旧计划回放仍严格。任务 2。
2. 同组不同模特或同图多人，智能穿搭不能强制变成一个人。任务 1、5。
3. 实拍鞋包属于商品，挂拍鞋包属于道具，只有可证实非商品的可见区域可改。任务 1、5。
4. 首图失败、图片上限不足、两个 worker 并发、重启，不能绕过首图依赖或引发全队列饥饿。任务 4、5。
5. 更换候选、移除首张、切店或审批期间发生变更，旧质检结果与确认不能套用。任务 6、7、8。

---

## 执行顺序与交付物

| 阶段 | 范围 | 完成标志 |
| --- | --- | --- |
| A | 任务 1–2，三种模式、可选授权、冻结规则 | 六个方向可直接选择，旧调用不变，功能仍关闭 |
| B | 任务 3–5，图库历史及增量分析、整组搭配、图像生成 | 一个组一套决策，申请与实际模式可追溯，样本不足可继续 |
| C | 任务 6–8，质检、换模式重做、对比审批、界面 | 新旧版本可对比，旧请求不能发布，审批和自动巡检路径一致 |
| D | 任务 9–10，效果反馈、隔离验收与灰度 | 反馈只读，开关、暂停和回退可验证，通过门槛后才开放 |

**现在可执行的离线样例**　[规则演练脚本](2027-01-01-replica-styling-check.py) 只依赖 Python 标准库。仓库根执行以下命令，预期 6 项通过。示例只验证切换、授权、评分、去重和计票逻辑，不读取生产数据，不出图，不代表应用已经实现。开发时把相同测试向量移到真实业务函数，避免维护两份线上规则。

```bash
python3 docs/superpowers/plans/2027-01-01-replica-styling-check.py
```

## 实施准备

下文路径以仓库根为准。O 代表 `deploy/mercado/addons/meli_optimization`，W 代表 `deploy/mercado/optimization_worker`，T 代表 `deploy/mercado/tests`。所有新增的 Odoo 模型与测试文件分别在 `O/models/__init__.py` 与 `O/tests/__init__.py` 导入。按任务分提交，只暂存本任务文件。开发时不连接生产库，不调用真实发布接口。

```bash
O=deploy/mercado/addons/meli_optimization
W=deploy/mercado/optimization_worker
T=deploy/mercado/tests
export PYTHONPATH="$PWD/deploy/mercado:$PWD/$W/tests"
PY="$PWD/.venv/bin/python"
if [ ! -x "$PY" ]; then PY=/Users/hugo_1/Workspace/PythonProject/odoo/.venv/bin/python; fi
worker_tests() { "$PY" -m unittest "$@"; }
ui_tests() { node --test "$T/test_workbench_actions.mjs" "$T/test_patrol_ui.mjs" "$T/test_workbench_ui.mjs"; }
odoo_tests() { "$PY" "$T/run_optimization_odoo.py" --http --browser; }
```

Odoo 测试脚本内部使用仓库根 `.venv/bin/python`、`.local/addons` 及 Homebrew PostgreSQL 16。在包含待测更改的开发工作树执行，缺失时只为测试挂接这两个依赖目录，结束移除本次创建的链接。使用脚本新建的独立临时集群。不要指向正式库。准备本地合成夹具，不提交真实商品图片、用户凭据或生产记录。

当前入口：`workbench_garment_generate → _submit_garment_plan ← _patrol_submit_reserved`。另有 `workbench_library_generate` 历史入口。现行 `outfit_plan.py` 固定人物和配饰，`host_session.py` 会纠正配饰、身份变化，`patrol_generation._composition_changed` 会拦截身份变化。三处语义必须一致。

### 贯穿各任务的验收样例

以粉色蕾丝中长裙和 #406 的第 2 张挂拍为例。以下为提议的智能穿搭观察结果节选，并非已生成图片或真实库字段。该帧里鞋包独立陈列，保留原鞋型和摆位。若服装参考已证明包属于商品，允许列表必须删除 bag。

```json
{
  "styling_mode": "coordinate",
  "styling_version": 1,
  "look": {
    "shoes": {"shape": "pointed", "color": "ivory"},
    "bag": {"shape": "structured_small", "color": "light_beige"}
  },
  "by_target": {
    "4767": [{"panel": 0, "display": "hanger", "allowed": ["shoes", "bag"]}]
  },
  "reasons": ["same_group_shape", "neutral_for_lace"]
}
```

夹具用 4767 表示爆款原图，正式计划必须映射到本案例克隆后的 target_artifact_id。严格复刻在同一画面保留黑包。智能造型在此格也不能生成人物。换成 #603 正面真人图时才可触发新模特首张依赖。

### 任务 1 · 固定搭配决策与边界

**文件** 新建 `O/domain/replica_styling.py`、`W/tests/test_replica_styling.py`，修改 `O/domain/__init__.py`，沿用 `W/domain.py` 加载纯业务规则。

- [ ] 编写测试 `test_strict_has_no_edit_slots`、`test_406_hanger_props_only`、`test_279_chart_and_collage`、`test_603_set_hems`、`test_merchandise_and_unknown_are_locked`、`test_multi_person_keeps_roles`。以设计文档的逐图事实构造数据，断言具体可改区域及禁止动作。
- [ ] 执行 `worker_tests test_replica_styling`，首次应因模块或接口缺失失败。
- [ ] 实现 `parse_mode(value: str) -> str` 和 `allowed_slots(mode: str, scene: dict) -> tuple[str, ...]`。每格记录 `display/framing/focus`、人物位置编号及 `shoes/bag/jewelry/hair/makeup/model` 各自的可见性、商品归属和证据图号。可见性限 `visible/partial/off_frame/unknown`，归属限 `product/prop/person/unknown`。局部可见只许可观察到的属性。按设计表取交集，不允许 host 自行解锁。
- [ ] 实现 `choose_look(product: dict, scenes: list[dict], examples: list[dict], mode: str) -> dict`。把设计 §3.2 六类建议作为受控词表，优先保留兼容的原搭配。输出 `look`、`model_policy=keep|replace`、`anchor_target_id`、`by_target`、`reasons`。每个目标按格保存允许改动项。无法可靠对应人物或没有合适人像时使用 keep。按清晰度、正面全身优先、原选图次序确定首张。
- [ ] 复跑上述命令，所有夹具通过，输入顺序平票结果稳定。提交 `feat: define bounded replica styling rules`。

### 任务 2 · 冻结手动与巡检模式

**文件** 修改 `O/models/garment_generation.py`、`library.py`、`patrol_policy.py`、`patrol_generation.py`、`patrol_usage.py`、`garment_read.py`。测试 `O/tests/test_garment_generation.py`、`test_patrol_schedule.py`、`test_patrol_generation.py`、`test_library.py`。

- [ ] 写测试覆盖新旧选图请求、无效值、跨店、同键不同模式、旧策略缺字段更新、旧计划回放、排队后改策略、合并触发及预览无写入。运行 `odoo_tests`，先确认智能请求被现有精确字段校验拒绝。
- [ ] 给 `_check_selection` 增加可选键 `styling_mode` 和 `allow_restyle`，只允许原字段集合、原集合加模式、或原集合加模式与严格布尔授权。预览返回有效模式。新模式进入请求摘要，旧请求保持原摘要。已用请求键换模式应报冲突。客户端不能提交 `look`、规则版本或质检结论。
- [ ] 在 `patrol.policy` 增加选择字段，数据库默认 strict 保证升级安全。扩展 `_DEFAULTS/_values/_criteria`，编辑时先取已有模式再处理缺省值。新界面显式提交 coordinate。用户切离 coordinate 必须清空授权。保存和预览都验证只有 coordinate 可设置 True。授权绑定策略版本或单次请求，服务端记录操作人和授权时间。重试摘要只包含原始授权值，不含动态时钟。用 `run.criteria` 冻结值构造巡检请求摘要与 `resolved`，不得从当前策略再读。保留 `_enqueue` 合并语义。
- [ ] `_freeze_garment_plan` 对新计划写入申请值 `styling_mode`、`allow_restyle`、`styling_version=1` 和 `rules_version`。请求、计划摘要覆盖模式，历史缺值只读解释为 strict。旧 `workbench_library_generate` 保持严格入口，启用智能模式的 UI 统一走 v2 选图与校验，缺同色依据时给出补选入口，禁止静默降级。
- [ ] 在 `workbench_garment_capabilities` 和巡检配置读接口返回授权店铺可选模式。新增服务端配置 `meli_optimization.styling_shop_ids`，默认空，错误配置关闭新增智能请求。保留已冻结任务的执行权检验。复跑 `odoo_tests`，提交 `feat: freeze styling mode per plan and patrol run`。

### 任务 3 · 新增图库自动分析、历史回填与全库检索

**文件** 新建 `O/models/styling_evidence.py`、`W/styling_observer.py`、`O/tests/test_styling_evidence.py`、`W/tests/test_styling_observer.py`，扩展 `O/domain/replica_styling.py`、`O/models/library.py`、`O/__manifest__.py`，新建 `W/styling_service.py`（任务 4 接入），新增 `O/data/styling_cron.xml`。复用 `O/models/library.py` 的 `_library_image` 和 `O/models/patrol_allocation.py` 的有效图组检查。

- [ ] 测试同款多图只投一票、两条可见不足、3 条中的 2 票可采纳、5 条中的 2 票不可采纳、过期摘要、不同公司和归档组排除。执行 `worker_tests test_styling_observer` 和 `odoo_tests`，验证缺少观察器时失败。
- [ ] 建内部模型 `meli.optimization.styling.evidence`，继承 protected，限制为内部读写。用公司、图库记录、图组摘要、观察版本做唯一键。仅缓存目标图的结构化可见事实，不缓存生成结果、脸部信息或其他商品的推荐结论。每次使用重验权限、完整度、当前摘要和归档标记。
- [ ] 实现 `observe_gallery(targets: list[dict]) -> list[dict]`。调用现有宿主视觉读取流程，分批核对图片摘要，输出任务 1 定义的观察、品类、场合、轮廓、色彩关系及关联目标 ID。只读图片，不调用生图。用图组级观察供内外组复用。部分观察只供当前构图，不纳入全库。
- [ ] 新入库或补齐的 complete 图组只写待分析记录，禁止在采集事务中等待模型。归档、权限撤销或换图后立刻从新查询排除。重采时相同来源与图片摘要复用观察，摘要变化仅重算受影响图及组内汇总。历史任务只读自己已冻结的结论。
- [ ] 新增 `_cron_styling_backfill(limit=25)`。每公司每 5 分钟按 ID 升序发现最多 25 组，独立保存游标、最高待扫 ID 和覆盖率，每轮结束回扫缺漏。仅对明确开启分析的公司执行。状态 `queued → reading → ready | failed | stale`，每次租约只领取 1 组，失败按 5、30 分钟两次退避，之后展示失败原因并允许人工重试。唯一键防并发，失败不阻塞后续记录。新出图和审批复核优先于历史回填。分析开关、每日组数预算（试点 50 组/公司）、暂停和错误率可监控。未授权店铺的私有记录不得跨店推荐。
- [ ] 为公司、授权范围、类别、状态和版本建索引。实现 `similarity(product, row) -> float`、`_styling_examples(product, library) -> list[dict]` 和 `attribute_consensus(rows, field) -> dict`。按设计 §3.1 的 20/20/15/15/10/10/10 权重排序。使用规范化品类与受控标签，百分位按同一有效池升序并列平均名次，公式为 (名次−1)/(总数−1)。每项缺值记零。先按来源取最新有效记录，再排除当前组及其别名，按分数排序，贪心排除与已选组图片摘要交集，≥60 分最多 20 组。不得先截取销量前 20。无图像的商品类别不得用标题推测。
- [ ] 新增回归向量 87.5 分、最高 20 组、重复商品、低于 60 分、无数据、10 组露鞋中 6 票、2 票、同数分歧和同款鞋色互斥。正常推荐至少 10 个有效样本，3–9 个弱参考，均需 ≥60% 同意。更少则回退本组或规则。保存推荐版本、属性级分母、参考来源及理由。统计不发送其他商品图片到生成任务，未完成历史分析不阻塞生成。
- [ ] 确认原 `rank_groups` 的排序、使用历史、审批数据未变。复跑本步两组测试，提交 `feat: derive styling evidence from authorized galleries`。

### 任务 4 · 整组只分析一次，控制并行与恢复

**文件** 新建 `O/models/styling_plan.py`，扩展 `W/styling_service.py`，新建 `O/tests/test_styling_plan.py`、`W/tests/test_styling_service.py`。修改 `O/models/garment_generation.py`、`optimization.py`、`library.py`、`O/controllers/api.py`、`W/client.py`、`W/image_service.py`。沿用现有受保护模型权限，禁止普通用户直接创建或改写观察结论。

- [ ] 写并发及恢复测试。两条图像执行通道只领取一次分析，旧租约迟到写入被拒，等待中的计划不阻塞后续严格任务，明确指定任务 ID 也不能绕过。运行 `worker_tests test_styling_service` 与 `odoo_tests`，确认缺失领取流程。
- [ ] 与 `_submit_garment_plan` 同事务为智能计划创建唯一 `meli.optimization.styling.plan`。字段包括 `company_id/plan_id/plan_digest/state/lease_epoch/lease_until/attempt/effective_mode/switch_reason/look/look_digest/anchor_target_id/anchor_artifact_id/anchor_digest/group_report/diagnostic`。状态依次为 `pending → analyzing → anchor_pending（可选）→ ready → checking → reviewed`，异常进入 `needs_review`。分析结果一次写入，`look_digest` 对冻结计划摘要、观察版本、来源摘要和完整 look 计算。首张结果另行绑定，不修改原计划。
- [ ] 在分析结束、首个生图请求之前调用 `resolve_mode(requested, allow_restyle, observations) -> (effective_mode, reason)`。应用设计 §1.2 全部条件。v1 自动升级要求有明确的整组风格需求，每个真人格只有一位可明确对应的成年模特，有可用正面首张，且搭配调整不能解决。仅接受两种可解释原因：`series_identity_conflict` 表示要求统一形象但多图用了不同模特，`styling_role_conflict` 表示明确的主题造型与原角色冲突且锁定人像时无法更改，例如通勤组保留了主题扮演的全脸造型。单纯模型主观认为不搭不能触发。缺一条件返回 coordinate 并在有冲突时提示。先确定实际模式再计算 look，结果与授权快照、依据、版本一起冻结。严格任务直接取 strict。后续领取、重放和质检只读 effective_mode，无权再次改写。增加缺授权、多人、局部、无法核实、手动重做、重复执行的负例。
- [ ] 图库分析使用独立的 `/internal/meli-optimization/styling/evidence/{claim,heartbeat,complete,fail}` POST 操作，与计划分析共用租约实现、分别校验作用域。worker 优先处理当前计划，空闲时才取历史。图像服务暂停或预算耗尽只停止新分析，不清空已完成观察。
- [ ] 在 `/internal/meli-optimization/styling/` 下提供 `claim`、`heartbeat`、`complete`、`fail` 四个 POST 操作。校验现有图片 worker 权限、公司、任务快照、租约随机令牌和 epoch。按阶段区分整组观察及组内复核。服务端只下发计划内允许的引用，重新计算允许区与摘要，拒绝越权或未知枚举。租约 180 秒，每 45 秒续约，分析临时错误最多重试两次，耗尽显示「搭配分析失败，可重试」。恢复只重新领取未完成的阶段。
- [ ] 在 `image_service` 的空闲通道中公平轮转分析、复核和原有任务。由 `W/styling_service.py` 运行只读视觉观察指令，沿用 `image_host.py` 的进程隔离和宿主目录，要求按目标与分格返回结构化 JSON，禁止调用生图。每次最多观察 5 张，拆批时重复使用同组基准图比对，不因批次丢失全组顺序。领取后提交事务再读取图片，禁止持数据库锁等待外部调用。智能任务在 `claim` 上锁后检查执行阶段，严格任务完全沿用原路径。新客户端在 claim 请求中单独声明 `styling_version=1`，与 `capabilities` 任务类型分离，旧客户端只能领取严格任务。新增 `meli_optimization.styling_paused` 布尔配置，默认关闭，开启时只阻止新智能分析和生图领取，保留回执、续租及核对路径。先升级服务端，再升级 worker，最后开放 UI。
- [ ] 首张依赖只作用于 replace 的真人目标。首张完成单图质检后绑定其候选 ID 和摘要，解锁其余真人构图。若首张被拒且无剩余候选，展示「首张造型待复核」，支持使用合格候选继续或放弃该计划。没有合格首张不得继续独立换人。尺码表和无人图不等首张。既有接管与结果回放允许读取原绑定，不新建生图请求。
- [ ] 复跑测试并验证 N 个选中目标仍只有 N 个逐图任务。提交 `feat: coordinate one recoverable styling plan per gallery`。

### 任务 5 · 分离生成指令、修正指令与用图记录

**文件** 修改 `W/handlers.py`、`outfit_plan.py`、`host_session.py`、`image_host.py`、`HOST_SESSION.md`、`O/domain/contracts.py`、`O/models/library.py`。测试 `W/tests/test_outfit_plan.py`、`test_garment_host.py`、`test_image_host_runner.py`、`test_image_adaptation.py`。

- [ ] 固定严格模式原输出作为基准。新增 `test_coordinate_changes_only_visible_props`、`test_restyle_anchor_is_not_a_garment_source`、`test_retry_preserves_mode_and_crop` 和 `test_capacity_keeps_color_and_length`。运行 `worker_tests test_outfit_plan test_garment_host test_image_host_runner test_image_adaptation`，确认原提示词仍锁死配饰。
- [ ] `_envelope` 在授权后传入目标对应的 `styling_context`，包含版本、模式、计划摘要、look_digest、当前格允许位、组内搭配和按需提供的首图引用。worker 在下载任何新增图片前核对公司、案例、计划、目标、摘要和来源类型。智能模式缺上下文拒绝生图，严格模式拒绝外来换人指令。
- [ ] 给 `validate_and_render` 添加可选关键字 `styling=None`。用 `render_styling(styling: dict, composition: dict) -> str` 生成限定范围的指令。按模式替换原来固定人物和配饰的句子，保留构图、长度、同色、无新增物品和反向约束。同步修改宿主选择、修订、图文适配和重新生成的说明。所有指令由受控枚举生成。
- [ ] 当前本地上限为 5 张，含 1 张目标。严格复刻和智能穿搭最多 4 张服装依据，智能造型带首张时最多 3 张服装依据。首张造型参考放在所有服装依据之后，单独标注只供模特和搭配一致性使用。Image 1 仍是当前爆款，Image 2 仍是最适合的服装依据。实际允许服装参考数为 `min(REFERENCE_LIMIT, 有效输入上限 - 1) - 造型参考数`，工具未披露上限时沿用已有本地上限。不得挤掉最近角度、同色依据、各件长度或图文必需来源。容量不足转人工并说明缺少几个位置。独立质检也需核算候选占位。
- [ ] `garment_usage` 和 `validate_garment_usage` 仅对智能计划增加 `styling={mode,version,look_digest,anchor_artifact_id,anchor_digest}`。无首张依赖时最后两项为 null。独立质检从服务端恢复同一组上下文，拒绝篡改和跨组首张。首张引用不进入 `selected_reference_ids`、衣长、同色依据或商品来源列表。
- [ ] 同步更新 `CORRECTIONS` 的模式分派，自动和人工重试共用。合规换鞋不能触发「恢复原配饰」，允许换人后只修正偏离组内模特的部分。复跑失败用例并比较严格模式基准，提交 `feat: apply scoped styling to generation and retries`。

### 任务 6 · 让质检、组内复核和审批使用同一判定

**文件** 修改 `W/outfit_quality.py`、`outfit_retry.py`、`host_session.py`、`styling_service.py`、`O/domain/contracts.py`、`O/models/styling_plan.py`、`patrol_generation.py`、`patrol_review.py`、`patrol_publish.py`、`workbench.py`。测试 `W/tests/test_outfit_quality.py`、`test_outfit_retry.py`、`test_garment_host.py`、`O/tests/test_patrol_generation.py`、`test_patrol_review.py`、`test_patrol_publish.py`、`test_styling_plan.py`。

- [ ] 先覆盖严格换鞋失败、智能穿搭换鞋通过但换人失败、智能造型换人通过但换姿势失败、错衣长不能由搭配确认放行、首张替换使组内报告失效。运行 `worker_tests test_outfit_quality test_outfit_retry test_garment_host` 和 `odoo_tests`，确认原规则无法区分授权差异。
- [ ] 保留现有七类 checks 和原 skill_report 格式。在智能计划报告单独增加 `styling_checks`，逐项检查 `footwear/accessories/hair_makeup/identity_policy/skin_lighting/natural_pose`。状态限 `pass/fail/unknown/not_visible`，附目标格号和原因码。不可见项对照观察校验，禁止统一填不可见。独立质检及候选比较都读同一授权范围。
- [ ] 对允许的鞋包变化，原 accessories 按是否超出授权判定。对 replace 的首张验证动作、人体比例、人数和自然度，后续验证同一形象。未经许可的身份变化仍报 `identity_changed`。不得直接删除 `_composition_changed` 中的身份和姿势保护。保留对原始违规报告的拒绝，禁止用高审美分抵消硬性缺陷。
- [ ] 搭配明显冲突时给出一个首要原因和定向修正，复用现有候选循环及请求记录。超出预算或仅审美存疑显示「搭配待复核」。完成、跳过或确定失败的目标齐备后，任务 4 的 checking 阶段比较实际候选与组内首张，逐个标注偏差。已完成的单图不自动另建生图任务。
- [ ] 对最终可选候选集合按目标、候选 ID、内容摘要与首张摘要绑定报告。审批摘要再包含实际排序、排除项、搭配确认人及版本。单纯排序只更新审批摘要，移除项重新汇总剩余比较结果，首张移除或替换须重新做组内复核。不得把旧确认套到新图。待复核的软性问题可逐图确认或排除。审批时分别处理长度、搭配和部分图组确认。
- [ ] 正常候选可进入统一方案预览和人工审批，仍执行原发布前平台回读与权限检查。未确认异常不能直接发布。测试模拟平台写入，断言未批准发出 0 次。复跑本阶段测试，提交 `feat: enforce mode-aware styling review and manual approval`。

### 任务 7 · 保留构图换模式重做与选择旧版

**文件** 新建 `O/models/styling_revision.py`、`O/tests/test_styling_revision.py`。修改 `O/models/patrol_review.py`、`patrol_run.py`、`patrol_usage.py`、`patrol_allocation.py`、`patrol_generation.py`、`patrol_publish.py`、`garment_generation.py`、`workbench.py`、`image_publish.py`。测试 `O/tests/test_patrol_review.py`、`test_patrol_usage.py`、`test_workbench.py`。

- [ ] 写六个有向切换测试，针对同一组断言目标图摘要、顺序、服装来源摘要、同色依据和 SKU 不变，计划 ID 和请求键改变。重复提交只生成一组，跨公司、错快照、同模式、已批准或有在途请求必须拒绝。运行 `odoo_tests` 确认旧接口不支持保留构图。
- [ ] 新增 `workbench_patrol_restyle(line_id, plan_id, rev, digest, styling_mode, key)` 与 `workbench_restyle_plan(case_id, plan_id, expected_revision, styling_mode, key)`。服务端鉴权和校验输入后返回请求回执及新状态。巡检复用 `_patrol_review_action` 的锁序、权限、旧版本比较与幂等回执。手动请求检查当前案例写权限和巡检互斥。保持 `workbench_patrol_redo` 原语义，避免把换模式误记为换爆款。
- [ ] 增加内部版本记录 `root_plan_id/parent_plan_id/plan_id/line_id/usage_id/request_key/actor_id/state/previous_manifest`，同一根计划一次只允许一条进行中版本。最初计划作为 V1，后续顺序递增。存原版搭配、排序、排除和审批清单作为对照，禁止复用已签署的确认。请求摘要含原计划、选择模式、原清单摘要和版本。新版本 `allow_restyle=False`。记录用户确认的来源版本和实际原始素材，当前审批顺序与排除只留在旧版，新版默认按最初冻结的目标顺序生成全部构图，确认框逐项列出原先已排除的位置及实际重做张数。回执丢失先按键查回，不重复扣费。
- [ ] 巡检重做沿用 `redo_checkpoint` 后台复核资格，显式记录 `kind=restyle`。复核通过从原 usage 复制锁定的图组、indices、digests 和引用，逐一检查来源仍可用。单独走保留原素材分支，禁止执行原 `_patrol_finish_redo` 清空选图逻辑或重新执行 `rank_groups`。快照、变体、图片摘要、授权失效时停止并给出重选原因。仅图库绑定偏好改变且原素材仍合规时提醒人工，保留原版可审批路径。
- [ ] 保留原 `UNIQUE(line_id,attempt)` 和 `UNIQUE(plan_id)`。锁定行后所有路径（包括原换组重做）统一使用该行历史最大 attempt + 1 新建 reserved usage，记录 `restyle_of_usage_id`，沿用 `_submit_garment_plan` 使其变 used。仅该授权重做允许复用这组构图，`_patrol_history` 对未来新巡检继续去重，`_patrol_counts` 按根使用记录计一次，实际模型调用分开记账。手动生成亦登记根关系。新增严格计划也可作为重做版本，无需等待智能分析。
- [ ] 新增 `workbench_select_styling_version(root_plan_id, plan_id, revision, digest, key)`。仅限同根且已结案的候选，重新核验范围和来源。申请新版本时先冻结审批，子版本未决不允许切走。终态失败或主动选回时让审批指向所选 usage，同步 line.attempt 和该次 decision.reference、allocation、selection 与目标映射，重建 manifest、revision 与预览，原有确认全部失效。审批、回读和发布只认当前版，其他版本只读。手动路径同样在 propose 和发布前校验活动版本。禁止混用两版任务 ID。
- [ ] 模拟两人同时批准和重做、V2 失败恢复 V1、V2→V1→V3、切换时原稿已变、已发布只读及重做资格失效。确认不会触发二次巡检或切换原策略。复跑 `odoo_tests`，提交 `feat: regenerate and compare styling versions without reallocating targets`。

### 任务 8 · 界面、故障恢复和验收

**文件** 修改 `O/static/src/workbench.js`、`workbench.xml`、`workbench.scss`、`patrol_panel.js`、`patrol_panel.xml`、`patrol_review.js`、`patrol_review.xml`、`patrol.scss`。测试 `T/test_workbench_actions.mjs`、`test_workbench_ui.mjs`、`test_patrol_ui.mjs`、`O/tests/test_patrol_browser.py`、`test_patrol_e2e.py`。

- [ ] 写 UI 测试覆盖三种说明、默认值、旧策略回显、提交负载、切店清空、预览迟到、重复点击、冻结后不可切换、重试复用模式、组内差异与人工确认。运行 `ui_tests`，验证缺选择器时失败。
- [ ] 三处共用同一行单选按钮和简短说明。在手动生成与巡检策略中仅 coordinate 显示可选换人授权，默认关闭。审批对照页显示原版、拟选模式、目标图数和调用提示，明确区分「保留构图，换模式重做」与「驳回换组重做」。审批单不展示自动升级选项。手动 `buildGarmentSelection` 传值，变更后清预览、重建请求键。旧提交结果未知时先回查。巡检传给保存、预览、立即运行和定时使用的配置快照。计划卡片和审批展示实际冻结模式，禁止按当前默认值回填历史。
- [ ] 把分析、等待首张、组内核对、待复核、容量不足和失败原因分别呈现。显示分析重试与查看首张按钮。没有可调整部位时显示「按原构图保留，无可调整部位」。已有任务数只统计目标图，分析不算额外一张。手动统一方案和巡检审批两边都能看到逐图问题。
- [ ] 执行下方回归命令，修复失败后提交 `feat: expose replica modes and styling review in the workbench`。

```bash
worker_tests test_replica_styling test_styling_observer test_styling_service test_outfit_plan test_outfit_quality test_garment_host test_image_host_runner test_outfit_retry test_image_service_execution test_image_adaptation test_image_recovery
ui_tests
odoo_tests
"$PY" "$T/run_optimization_odoo.py" --patrol-concurrency
git diff --check e5c4fd2ba
```

### 任务 9 · 记录结果，评估推荐规则

**文件** 新建 `O/models/styling_feedback.py`、`O/tests/test_styling_feedback.py`。修改 `O/models/effects.py`、`patrol_review.py`、`workbench.py`、`O/static/src/patrol_review.js`、`patrol_review.xml`、`workbench.js`、`workbench.xml`。回归 `O/tests/test_effect_sync.py`。

- [ ] 写测试覆盖审批回执重放、发布回读失败、同商品短期多次换图、广告和自然流量混淆、断货、跨店、零分母和不足 30 个样本。运行 `odoo_tests` 确认尚无反馈记录。
- [ ] 在审批、重做、版本选择时按事件唯一键记录版号、请求与实际模式、规则版本、匿名搭配摘要及人工选择理由。关联 `_effect_record_publication` 已核验事件，禁止额外调用刊登接口。用户未启用效果同步时标记「暂无效果数据」，不改变开关。
- [ ] 实现 `_styling_weekly_summary(shop_id, category, mode, end_date)`，按设计 §5 计算前后完整窗口，用已存在的 visits、orders、conversion_orders 和 ads 汇总。分别报告审批率、重做率、失败率、每张合格图调用数及可比发布事件。有效分母为零显示未知。首期给出可审阅的周报，禁止自动更新权重。
- [ ] 复跑 `odoo_tests`，确认冻结计划不会因新反馈或新图库而改变。提交 `feat: track styling decisions and comparable publication outcomes`。

### 任务 10 · 视觉试验、发布和回退

**文件** 新建实施时的验收记录 `docs/superpowers/plans/replica-styling-acceptance.md`。记录提交、规则版本、匿名测试组编号、逐项通过率、人工结论、单组等待时间及生成次数，不存原图或凭据。

- [ ] 在隔离测试库以同一批获准使用的输入做三模式对照。至少 6 个商品，每种模式每款取同样 4 张目标，共 72 个目标位，分别覆盖设计表六类场合。手动与巡检各跑一半，另选一组做两条入口的同输入对照。独立加入挂拍、局部、多人、图文、尺码表、无脸、在售配饰、不同颜色同款、缺首图容量等边界样本。
- [ ] 两位运营人员隐藏模式名称分别看图。每张核对商品、颜色与长度、构图和允许变化，再对可见的鞋服协调、妆发自然、配饰主次和组内一致性打「通过 / 需调整 / 不适用」。争议交第三人。按适用项统计，另报未出图、跳过和需复核数，不能用不可见或少生成掩盖问题。
- [ ] 建议上线门槛为严格流程回归全通过，商品及构图硬错误误放 0，越权换人 0，未审批发布 0。两智能模式分别计算，每项至少 10 个可评样本，搭配与自然度通过率均 ≥90%，组内一致性至少 6 组且全部通过。不足样本先补测。记录与严格模式相比鞋服搭配改善数及退步数，改善不多于退步时暂缓扩大试点。
- [ ] 另测完整图库入库更新、25 组断点恢复、预算暂停及恢复、授权撤销、全库无同类样本、自动切换开关两种状态。对确认重做的 6 个方向逐一核对最终发布预览引用正确版本。交付表列出模式、原图摘要、计划版本、预测与实际审批状态、模型调用数和可复现失败原因。
- [ ] 开关关闭时在测试环境升级模块，验证历史任务、审批和索引。先部署兼容后端，再更新 worker，最后刷新前端资源。仅对指定试点店铺开放，确认队列、分析租约、首张等待、人工审批、计费调用和服务健康后再扩大。生产发布及真实生图需单独安排。
- [ ] 回退演练先清空新增智能计划的店铺白名单，严格任务照常。通过独立的执行暂停配置 `meli_optimization.styling_paused` 暂停新的智能领取，仍允许续租、结果回放和只读复核，保留在途回执和已冻结计划，人工核对结果未知的请求。不删除记录，不用旧 worker 消费智能任务。待在途请求清空、已生成计划可继续查看后再决定是否回退程序。提交验收记录，任一硬门槛未通过就保持关闭。

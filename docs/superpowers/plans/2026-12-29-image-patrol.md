# 店铺自动巡检换图 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal**　每天按图片变体筛选在售商品，优先使用跨店绑定的公司图库服装图，匹配未用过的整组爆款构图，人工一次审批后由后台发布并核验。

**Architecture**　业务状态保存在现有 Odoo 插件，四个巡检模型加一个图库绑定模型。每分钟调度只创建批次，独立 Worker 分阶段推进，复用现有生成、质检、确认和发布机制。一个变体的参考图、爆款构图、发布前在售图分别留证。

**Tech Stack**　Odoo 19.0、Python、PostgreSQL 16、Owl、现有 optimization_worker、unittest、Odoo TransactionCase / HttpCase、Node test。

**Spec**　[已批准的设计](../specs/2026-12-29-image-patrol-design.md) · 设计提交 `e6f87fbc4`，代码基线 `8f4a1e815`。执行前同时阅读两份文件。本文给出实现选择，范围以设计为准。

## Global Constraints

- 首发限已授权的 MLM 跨境传统刊登和无变体普通刊登。本土只读、User Product、影响其他站点或其他刊登的目标均不进入自动生成或发布。
- 每策略一家店，默认北京时间 02:00，库存 > 15、近 168 小时 paid 订单 < 3、距核验成功 > 14 × 24 小时或从未换图、断码不限。零库存 SKU 即断码，未知量不可当零。
- 同色同花型合并尺码，订单按商品 ID 共用。巡检、参考选择、去重、审批和发布按图片变体独立执行，无每日上限。
- 明确图库绑定优先，其次唯一可信同源图库，最后原始快照。不自动混用服装来源，不复用已知 AI 图。跨店共享限定同公司，不共享审批和发布权限。
- 所有平台精确同类别、同一爆款整组、同变体永久排除使用过的组或任一目标原图。均衡复用无硬上限，不按相似度、袖长或裙长筛选。
- 只有人工审过的有序清单可发布。只修改目标组图片，保留其他 SKU、标题、价格、视频、库存和营销设置。未知写入先核对。
- 新开关默认关闭。开发只用隔离库和模拟平台，禁止真实生成、发布、合并、安装正式服务或连接业务库。OpenClaw 管理工具是后续可选入口，首版无代理审批。

## Review Focus

1. 同款蓝色和粉色共享订单，蓝色一个 SKU 为 0 时粉色不断码，见任务 6。
2. 同源商品解绑或换版后，旧映射不得被自动复活，已冻结计划可追溯，见任务 2、9、12。
3. 原始快照已被生成结果替换，第二轮仍需可信原图，新入库后切到公司图库，见任务 9。
4. 两个策略同时抢同一变体，或手工计划与巡检重叠，最多一次自动生成，见任务 8、11、12。
5. 蓝色发布后粉色排队，根图库变化或上传回执丢失，既不能覆盖蓝色也不能重复派发，见任务 16、17。

---

## 文件边界与执行顺序

所有命令从开发工作树根目录执行。路径前缀 `O=deploy/mercado/addons/meli_optimization`，`W=deploy/mercado/optimization_worker`，`T=deploy/mercado/tests`，`S=O/static/src`。下文文件路径以这些目录为基准。新 Odoo 模型文件和测试分别加入相应 `__init__.py`，资产、数据文件进 `O/__manifest__.py`，测试类标记 post_install、-at_install。每个任务只提交其文件及必要注册改动。

| 交付单元 | 文件边界 | 可独立验收的结果 |
| --- | --- | --- |
| A · 1–3 | garment_binding、garment_read、图库面板 | 可独立演示绑定、改绑、按商品反查，无生成副作用 |
| B · 4–8 | patrol_policy、patrol_run、patrol_dispatch、patrol_scan、patrol_case、patrol_worker | 可预览一店的命中明细及异常，不创建真实平台写入 |
| C · 9–12 | patrol_reference、patrol_usage、patrol_allocation、patrol_generation | 模拟整组复刻、故障续跑、永久去重及均衡统计 |
| D · 13–15 | patrol_review、patrol_panel、patrol_review 组件 | 完成策略和审批交互，写入关闭时仅保存批准凭证 |
| E · 16–18 | patrol_publish、image_publish、patrol_launchd、隔离端到端测试 | 浏览器退出仍可核验发布，异常可恢复，交付试点手册 |

依赖顺序为 A 与 B 各自内部顺序执行，9 依赖 2、8，10 依赖 8，11–18 依次执行。多个单元会修改相同的注册文件，按任务顺序合并。系统内开关由管理员维护，`meli_optimization.patrol_enabled` 控制调度及新生成，`meli_optimization.patrol_publish_enabled` 控制每次平台写入。暂停单条策略只停新调度，两开关都不阻止只读核对。

### 现有测试入口

在独立工作树仅链接现成解释器环境和依赖目录，禁止把主树整份 .local 配置链接进来。已有路径先核对，保留现有内容。使用仓库提供的临时 PostgreSQL 集群脚本，测试期间串行占用本地测试端口。以下命令在同一个 shell 会话准备。

```bash
export O=deploy/mercado/addons/meli_optimization W=deploy/mercado/optimization_worker T=deploy/mercado/tests
export S="$O/static/src"
BASE=/Users/hugo_1/Workspace/PythonProject/odoo
test -e .venv || ln -s "$BASE/.venv" .venv
mkdir -p .local
test -e .local/addons || ln -s "$BASE/.local/addons" .local/addons
export PY="$PWD/.venv/bin/python"
test -x "$PY" && test -x /opt/homebrew/opt/postgresql@16/bin/initdb
function patrol_orm_suite() { "$PY" "$T/run_optimization_odoo.py" "$@"; }
function patrol_unit_suite() { (cd "$T" && "$PY" -B -m unittest "$@" -v); }
function patrol_node_suite() { node --test "$T/test_workbench_actions.mjs" "$T/test_workbench_ui.mjs" "$T/test_patrol_ui.mjs"; }
patrol_unit_suite test_auto_screen test_effects test_image_batch_plan test_screening_resume test_screening_worker
(cd deploy/mercado && "$PY" -B -m unittest optimization_worker.tests.test_garment_color optimization_worker.tests.test_garment_collect)
```

基线分别为 68、14 项。先记录原有失败。测试红灯必须指向本任务缺失的行为或接口，环境故障、零用例不算。Odoo 用例运行时核对目标类被收集，绿色要求命令退出 0 且无失败、错误或目标跳过。纯逻辑测试沿用 `T/test_image_batch_plan.py` 的 optimization_unit 导入方式。下列断言为用例核心，self 指各自测试类的 fixture，`ui` 代表已授权的 `meli.optimization.case`，不能用假实现替代被测方法。

### 共同契约

- 写 RPC 的 `key: str` 为 UUID，`rev: int` 为预期版本号。相同前缀的斜杠写法表示多个独立方法，例如 workbench_patrol_pause 和 workbench_patrol_resume。每个接口校验精确字段、身份、公司、权限及版本。重放相同请求返回相同结果，键复用但输入不同报错。对原记录附加受保护的请求摘要及结果，创建类操作用唯一键。服务端只接受白名单 ID，不相信浏览器传来的图片字节、卖家或角色。
- 模型前缀 `meli.optimization.`。下文 `Policy/Run/Line/Usage/Binding/Case` 指相应 ORM 单记录。跨进程参数只传 ID 和租约令牌。时间统一 UTC，窗口运算用带时区 datetime，在 ORM 边界显式转换。所有测试 ID 和图片均为合成夹具。
- `Target = dict(company_id, shop_id, site, item_id, parent_id, variant_key, members, site_members, seller_id, signature)`。成员为已排序的平台 ID 字符串列表。稳定键取非尺码属性签名或 default，case 原有 variant_identity 仍按成员计算。不得把网页色板编号当站点 SKU ID。
- 策略 values 使用 shop_id、name、timezone、local_time、stock_gt、orders_lt、days_gt、size_mode，默认 Asia/Shanghai、02:00、15、3、14、any。每轮固化实际执行人、店铺及卖家。更新传 id 和版本。读取按页返回 rows、total、page，预览和执行返回 run_id，审批返回 state、revision、confirmation_id。
- `Reference = dict(kind, binding_id, version_id, snapshot_id, line_ids, artifact_ids, digests, anchor_ref, reason)`，kind 取 bound、same_source、snapshot、blocked。目标爆款另存 library_id、result_hash、group_key、indices、digests。审批槽位 `Slot = dict(kind, task_id, artifact_id, digest)`，kind 取 generated 或 source_chart。字段不适用时用空值，服务端重建真实归属。
- 扫描状态 queued → scanning → complete 或 incomplete。明细按用途分成未命中、已占用、待分类、待补资料、待补库、待核对，以及 eligible → preparing → reserved → generating → review → approved → publishing → published。failed、skipped 终止本次尝试，unknown 保持互斥。状态转换检查上一步、版本和租约，扫描结束与下游完成分开计数。

### Task 1　核验策略与图库共用的目标身份

**文件**　新增 `O/domain/patrol_target.py`。修改 `O/models/variant_workbench.py`。测试 `T/test_patrol_target.py`。

**依赖接口**　traditional_groups(parent)、bind_site_variations(groups, site_variations)、collect_preflight(get,item_id,site,seller_id,marketplace_seller_id,logistic_type,variant_id=None)

**交付接口**　verified_targets(shop_info: dict, item: dict, parent: dict, scope: dict) -> list[dict]，每项含 target: Target、sku_qty: dict、reason: str。_patrol_targets(shop_id: int,item_id: str) -> list[dict] 封装只读核验。

- [ ] 写失败用例 `test_signature_does_not_merge_patterns`，在测试夹具中构造并执行下列断言所对应的场景。

```python
def test_signature_does_not_merge_patterns(self):
    assert blue["variant_key"] != floral["variant_key"]
    assert blue["variant_key"] == blue_plus_xl["variant_key"]
    assert ambiguous["reason"] == "group_unverified"
    assert multi_site["reason"] == "cross_site"
```

- [ ] 运行 `patrol_unit_suite test_patrol_target`，确认以上用例因缺少本任务接口或预期行为而失败。
- [ ] 构造父子 ID 不同、同色不同花型、无规格、增加 XL、站点缺绑和多站点夹具。基于既有属性签名和组内图序验证，成员归属必须唯一，记录站点库存，拒绝多站点和非传统模型。将平台读取封装进受店铺权限约束的方法。
- [ ] 重跑 `patrol_unit_suite test_patrol_target`，目标用例和已有回归均通过。
- [ ] 核对差异并提交本任务。

```bash
git add -- "$O/domain/patrol_target.py" "$O/models/variant_workbench.py" "$T/test_patrol_target.py"
git diff --cached --check && git commit -m "feat: verify shop-bound patrol targets"
```

### Task 2　公司图库跨店铺绑定

**文件**　新增 `O/models/garment_binding.py`。修改 `O/models/garment_read.py`、`O/security/security.xml`、`O/security/ir.model.access.csv`。测试 `O/tests/test_garment_binding.py`。

**依赖接口**　_patrol_targets(shop_id,item_id)、_garment_access(write=True)、_wb_store(shop_id)

**交付接口**　workbench_garment_binding_preview(garment_id:int,rows:list[dict])->dict，workbench_garment_binding_apply(garment_id:int,rows:list[dict],digest:str,key:str)->dict，workbench_garment_binding_list(garment_id:int,page:int=0)->dict，workbench_garment_binding_unbind(binding_id:int,rev:int,key:str)->dict，_patrol_binding(target:dict)->dict 返回有效行及显式解除的来源 ID。

- [ ] 写失败用例 `TestGarmentBinding.test_two_shops_three_targets`，在测试夹具中构造并执行下列断言所对应的场景。

```python
def test_two_shops_three_targets(self):
    self.assertEqual(active, {(1584,"A","blue"),(1584,"B","blue"),(1585,"C","blue")})
    self.assertEqual(after_unbind, active - {(1584,"B","blue")})
    self.assertEqual(replayed, receipt)
    self.assertEqual(concurrent_active_count, 1)
```

- [ ] 运行 `patrol_orm_suite`，确认以上用例因缺少本任务接口或预期行为而失败。
- [ ] 沿用 GarmentSelectionCase，A/B/C 是映射到模拟 MLM 编号的别名。每行明确 shop_id、item_id、variant_key、可选 anchor_line_id 及改绑前版本。新增受保护的 garment.binding，字段按设计第 5 节，建活动目标部分唯一索引。显式改绑先关闭旧行，绑定与解绑均留痕。店铺改绑、越权、伪造锚点、跨公司、普通 ORM 写入、并发提交均须拒绝或幂等。为 workbench_garments 加授权后的计数、按目标店铺和商品反查。
- [ ] 重跑 `patrol_orm_suite`，目标用例和已有回归均通过。
- [ ] 核对差异并提交本任务。

```bash
git add -- "$O/models/garment_binding.py" "$O/models/garment_read.py" "$O/security/security.xml" "$O/security/ir.model.access.csv" "$O/tests/test_garment_binding.py" "$O/models/__init__.py" "$O/tests/__init__.py"
git diff --cached --check && git commit -m "feat: bind one company garment to multiple listing variants"
```

### Task 3　公司图库绑定操作面板

**文件**　新增 `S/garment_binding.js`、`S/garment_binding.xml`。修改 `S/workbench.js`、`S/workbench.xml`、`S/workbench.scss`、`O/__manifest__.py`。测试 `T/test_patrol_ui.mjs`。

**依赖接口**　任务 2 的四个绑定 RPC 及现有公司图库详情

**交付接口**　GarmentBindingPanel 组件，props 为 garmentId:number、onClose:Function、onChanged:Function。parseBindingRows(shopId:number,text:string):object[]。

- [ ] 写失败用例 `binding_rows_preserve_shop_and_reset_on_switch`，在测试夹具中构造并执行下列断言所对应的场景。

```javascript
test('binding_rows_preserve_shop_and_reset_on_switch', async () => {
  assert.deepEqual(parseBindingRows(1584,"MLM11\nMLM11 MLM12").map(r=>r.item_id),["MLM11","MLM12"]);
  assert.equal(staleResponseApplied,false);
  assert.equal(multiVariantSaveEnabled,false);
});
```

- [ ] 运行 `patrol_node_suite`，确认以上用例因缺少本任务接口或预期行为而失败。
- [ ] 复用 ScreeningRunPanel 生命周期和 Node mock。增加“绑定商品”、可见绑定数、反查、店铺分批粘贴、单组默认、多组明确选择、同色依据、重复与冲突提示、解绑和改绑。切店、关闭弹窗时使过期响应失效。模拟跨店三行后只移除一行。
- [ ] 重跑 `patrol_node_suite`，目标用例和已有回归均通过。
- [ ] 核对差异并提交本任务。

```bash
git add -- "$S/garment_binding.js" "$S/garment_binding.xml" "$S/workbench.js" "$S/workbench.xml" "$S/workbench.scss" "$O/__manifest__.py" "$T/test_patrol_ui.mjs"
git diff --cached --check && git commit -m "feat: manage garment bindings in the workbench"
```

### Task 4　策略、批次与定时调度

**文件**　新增 `O/models/patrol_policy.py`、`O/models/patrol_run.py`、`O/data/patrol_cron.xml`。修改 `O/security/security.xml`、`O/security/ir.model.access.csv`、`O/__manifest__.py`。测试 `O/tests/test_patrol_schedule.py`。

**依赖接口**　protected、_wb_store、_authorize、canonical_hash

**交付接口**　workbench_patrol_save(values:dict,rev:int,key:str)->dict，workbench_patrol_pause/resume(policy_id:int,rev:int,key:str)->dict，workbench_patrol_policies(page:int=0)->dict，workbench_patrol_preview(values:dict,key:str)->dict，workbench_patrol_run(policy_id:int,rev:int,key:str)->dict。Policy._cron_patrol_due(now:datetime|None=None)->int 返回新建数。

- [ ] 写失败用例 `TestPatrolSchedule.test_due_once_and_manual_replay`，在测试夹具中构造并执行下列断言所对应的场景。

```python
def test_due_once_and_manual_replay(self):
    self.assertEqual((first, second), (1, 0))
    self.assertEqual(policy.next_run_at, datetime(2026,12,29,18,0))
    self.assertEqual(retry["run_id"], manual["run_id"])
    self.assertEqual(cases_after_preview,cases_before_preview)
```

- [ ] 运行 `patrol_orm_suite`，确认以上用例因缺少本任务接口或预期行为而失败。
- [ ] 在 2026-12-28 18:00 UTC 到期，02:00 上海时间。建立 patrol.policy/run/line 及 ACL，字段按设计第 5 节，save 新建 rev=0、草稿无任务。冻结策略和店铺身份。唯一键覆盖当地业务日及手动请求，两个事务同时到期只产生一轮。每分钟 cron 调用同一方法，恢复补最近一次，已有扫描合并记原因。preview 可用未保存配置，策略暂停不取消已审单。
- [ ] 重跑 `patrol_orm_suite`，目标用例和已有回归均通过。
- [ ] 核对差异并提交本任务。

```bash
git add -- "$O/models/patrol_policy.py" "$O/models/patrol_run.py" "$O/data/patrol_cron.xml" "$O/security/security.xml" "$O/security/ir.model.access.csv" "$O/__manifest__.py" "$O/tests/test_patrol_schedule.py" "$O/models/__init__.py" "$O/tests/__init__.py"
git diff --cached --check && git commit -m "feat: schedule idempotent daily patrols"
```

### Task 5　分阶段领取与独立执行进程

**文件**　新增 `O/models/patrol_dispatch.py`、`W/patrol_worker.py`。修改 `O/models/patrol_run.py`。测试 `T/test_patrol_worker.py`、`O/tests/test_patrol_dispatch.py`。

**依赖接口**　Policy._cron_patrol_due(now)、db_target.probe/check_cursor、screening_worker.py 的 Registry 和独立游标方式

**交付接口**　Case._patrol_claim(role:str,now:datetime)->tuple[str,int,str]|None，Case._patrol_advance(kind:str,record_id:int,token:str)->dict。Worker 的 step(role:str)->bool，每次领取和推进分事务。

- [ ] 写失败用例 `TestPatrolDispatch.test_reclaimed_lease_cannot_complete`，在测试夹具中构造并执行下列断言所对应的场景。

```python
def test_reclaimed_lease_cannot_complete(self):
    self.assertNotEqual(first_token, replacement_token)
    self.assertEqual(stale["code"],"lease_lost")
    self.assertEqual(saved_revision, revision_before_stale)
    self.assertEqual(next_shop, other_shop)
```

- [ ] 运行 `patrol_unit_suite test_patrol_worker && patrol_orm_suite`，确认以上用例因缺少本任务接口或预期行为而失败。
- [ ] Worker 支持 --once/--serve 和 --role scan|publish|all。scan 每分钟调用同一到期方法，兼容 odoo_launchd.py 关闭 cron 线程的配置。按店铺轮转、FOR UPDATE SKIP LOCKED、令牌及超时回收。默认租约 300 秒，长步骤在独立游标续租，禁止失效执行者提交。推进按已注册阶段分发，后续任务逐个接入，未接入阶段不领取。仅调度用管理环境，业务动作切回实际操作者。模拟校验错误时进程拒绝运行。
- [ ] 重跑 `patrol_unit_suite test_patrol_worker && patrol_orm_suite`，目标用例和已有回归均通过。
- [ ] 核对差异并提交本任务。

```bash
git add -- "$O/models/patrol_dispatch.py" "$W/patrol_worker.py" "$O/models/patrol_run.py" "$T/test_patrol_worker.py" "$O/tests/test_patrol_dispatch.py" "$O/models/__init__.py" "$O/tests/__init__.py"
git diff --cached --check && git commit -m "feat: lease patrol steps in a database-checked worker"
```

### Task 6　库存、断码、订单去重和时间边界

**文件**　新增 `O/domain/patrol_filter.py`。修改 `O/models/effect_sources.py`。测试 `T/test_patrol_filter.py`。

**依赖接口**　任务 1 的 sku_qty、listing_order_counts(shop,items,end) 的订单归属解析

**交付接口**　evaluate(qty:dict,orders:int|None,last_verified:datetime|None,end:datetime,filters:dict)->dict 返回 eligible、stock、broken、zero_skus、reasons。paid_pairs(groups:list,detail:Callable,scope:dict)->set[tuple[str,str]] 返回商品号与订单号。

- [ ] 写失败用例 `test_blue_only_and_paid_window`，在测试夹具中构造并执行下列断言所对应的场景。

```python
def test_blue_only_and_paid_window(self):
    assert (blue["stock"],blue["broken"],pink["broken"]) == (18,True,False)
    assert blue_only == ["blue"] and intact_only == ["pink"]
    assert [at_15,at_16,orders_3,exact_14d,over_by_1s,never] == [False,True,False,False,True,True]
    assert pairs == {("MLM11","42"),("MLM12","42")}
    assert not missing["eligible"]
```

- [ ] 运行 `patrol_unit_suite test_patrol_filter`，确认以上用例因缺少本任务接口或预期行为而失败。
- [ ] 用 8/0/10、6/5/6，模拟同款两尺码三件一单、另一商品同单、窗口起点和终点、取消单、组合包、缺失与非法库存。broken 模式 any/broken/intact。提取现有按订单归属逻辑给两条路径共享，保留 listing_order_counts 原签名和旧筛选件数语义。重复订单行去重，分页重复单号视为不完整。
- [ ] 重跑 `patrol_unit_suite test_patrol_filter`，目标用例和已有回归均通过。
- [ ] 核对差异并提交本任务。

```bash
git add -- "$O/domain/patrol_filter.py" "$O/models/effect_sources.py" "$T/test_patrol_filter.py"
git diff --cached --check && git commit -m "feat: evaluate variant stock and paid listing orders"
```

### Task 7　可恢复的只读扫描与预览

**文件**　新增 `O/models/patrol_scan.py`。修改 `O/domain/screening.py`、`O/models/screening.py`、`O/models/effect_sources.py`、`O/models/patrol_dispatch.py`。测试 `O/tests/test_patrol_scan.py`。

**依赖接口**　verified_targets、paid_pairs、evaluate、_patrol_advance

**交付接口**　Case._patrol_scan_step(run:Run)->dict，_patrol_last_change(target:dict)->dict 返回 verified_at、unknown。workbench_patrol_runs(page:int=0)->dict，workbench_patrol_lines(run_id:int|None,page:int=0,filters:dict|None=None)->dict。

- [ ] 写失败用例 `TestPatrolScan.test_incomplete_never_means_zero`，在测试夹具中构造并执行下列断言所对应的场景。

```python
def test_incomplete_never_means_zero(self):
    self.assertEqual(split_ranges, [(start,mid),(mid,end)])
    self.assertEqual(incomplete.state,"incomplete")
    self.assertEqual(incomplete_released,0)
    self.assertEqual((preview_cases, preview_tasks),(0,0))
    self.assertEqual(no_orders_count,0)
```

- [ ] 运行 `patrol_orm_suite`，确认以上用例因缺少本任务接口或预期行为而失败。
- [ ] 拆出 collect_shop 的在售清单读取，保留二次清单核对和站点身份，不传 sales_max。固定 T，按店分页读取 /marketplace/orders/search 和必要详情。超过 1000 组二分 UTC 毫秒窗口，终点传 end−1ms。无法细分、商品超窗、清单漂移、重复页、缺证据阻断整轮。单变体异常只隔离对应范围。按发布范围查 published 和效果时间，未知单独标注。固定顺序恢复检查点，暂时读取失败再试 2 次并尊重 Retry-After。只存最小去重证据，完整后释放，预览永不进入执行队列。 列表按已授权店铺分页，未接入的下游能力在结果中标注未评估。
- [ ] 重跑 `patrol_orm_suite`，目标用例和已有回归均通过。
- [ ] 核对差异并提交本任务。

```bash
git add -- "$O/models/patrol_scan.py" "$O/domain/screening.py" "$O/models/screening.py" "$O/models/effect_sources.py" "$O/models/patrol_dispatch.py" "$O/tests/test_patrol_scan.py" "$O/models/__init__.py" "$O/tests/__init__.py"
git diff --cached --check && git commit -m "feat: resume complete shop scans without counting missing data as zero"
```

### Task 8　复用优化记录和保护变体身份

**文件**　新增 `O/models/patrol_case.py`。修改 `O/models/variant_workbench.py`、`O/models/patrol_run.py`、`O/models/patrol_dispatch.py`。测试 `O/tests/test_patrol_case.py`。

**依赖接口**　_patrol_targets、workbench_variant_preview/create、_patrol_last_change、snapshot_gallery

**交付接口**　Case._patrol_prepare(line:Line)->dict 返回 case_id、snapshot_id、revision 或 blocked 原因。_patrol_lineage(target:dict)->dict 返回 case_ids、identities、conflict。

- [ ] 写失败用例 `TestPatrolCase.test_size_append_keeps_history`，在测试夹具中构造并执行下列断言所对应的场景。

```python
def test_size_append_keeps_history(self):
    self.assertEqual(before_case.id, after_case.id)
    self.assertNotEqual(old_snapshot.id, new_snapshot.id)
    self.assertIn(old_identity, history["identities"])
    self.assertEqual((concurrent_winners, overlapping_cases),(1,0))
    self.assertEqual(split["code"],"identity_review")
```

- [ ] 运行 `patrol_orm_suite`，确认以上用例因缺少本任务接口或预期行为而失败。
- [ ] 复用商品创建锁，活动流程部分唯一索引覆盖公司、店、商品、稳定变体键。检查手动在途、待确认及未知写入。唯一同签名且成员重叠时沿用 case，在内部护栏下保存历史身份并新增核验快照，旧审批失效。无交集或拆并待核对。非预览且无旧记录才建批与 case。接入扫描的历史查询及 Worker。 只有在扫描完整且需要执行时才创建优化记录，身份不明的旧方案不重新派发。 预览检查既有手工任务但不执行任何状态迁移。
- [ ] 重跑 `patrol_orm_suite`，目标用例和已有回归均通过。
- [ ] 核对差异并提交本任务。

```bash
git add -- "$O/models/patrol_case.py" "$O/models/variant_workbench.py" "$O/models/patrol_run.py" "$O/models/patrol_dispatch.py" "$O/tests/test_patrol_case.py" "$O/models/__init__.py" "$O/tests/__init__.py"
git diff --cached --check && git commit -m "feat: preserve image variant lineage across size changes"
```

### Task 9　每轮解析服装来源与快照兜底

**文件**　新增 `O/models/patrol_reference.py`。修改 `O/models/garment_generation.py`、`O/models/patrol_scan.py`、`O/models/patrol_case.py`。测试 `O/tests/test_patrol_reference.py`。

**依赖接口**　_patrol_binding、_patrol_lineage、_originals、_company_images、target_color、workbench_archive_snapshot_gallery

**交付接口**　Case._patrol_reference(line:Line,*,preview:bool)->dict 返回 Reference。_patrol_resolve_inputs(line:Line,ref:dict)->dict 返回已核验的选图信息。

- [ ] 写失败用例 `TestPatrolReference.test_second_round_uses_original_then_company`，在测试夹具中构造并执行下列断言所对应的场景。

```python
def test_second_round_uses_original_then_company(self):
    self.assertEqual([first, second, third],["snapshot","snapshot","bound"])
    self.assertEqual(round2_ids, original_ids)
    self.assertTrue(set(round2_ids).isdisjoint(generated_ids))
    self.assertEqual(empty_bound_fallback,"same_source")
    self.assertEqual((ambiguous,cos_pending,anchor_removed),("blocked",)*3)
```

- [ ] 运行 `patrol_orm_suite`，确认以上用例因缺少本任务接口或预期行为而失败。
- [ ] 按明确绑定、唯一同源、同变体可信历史原图逐级查找。无可用服装图才回退，排除显式解绑、已知生成图、其他花型，失权、冲突和临时故障不降级。以摘要找回同色依据。预览不归档，缺证据显示原因。执行时仅必要时补档。基准快照同 case，当前快照仍绑定发布范围。受保护内部路径解析旧基准，不向公开 RPC 开放旧快照。贯通预览与执行。 参考解析完成后再分配爆款。预览时若尚未建档且无图库，返回预计快照来源并标记待归档，不创建 case。
- [ ] 重跑 `patrol_orm_suite`，目标用例和已有回归均通过。
- [ ] 核对差异并提交本任务。

```bash
git add -- "$O/models/patrol_reference.py" "$O/models/garment_generation.py" "$O/models/patrol_scan.py" "$O/models/patrol_case.py" "$O/tests/test_patrol_reference.py" "$O/models/__init__.py" "$O/tests/__init__.py"
git diff --cached --check && git commit -m "feat: prefer current company garment references over original snapshots"
```

### Task 10　手工与巡检复刻的统一历史

**文件**　新增 `O/models/patrol_usage.py`。修改 `O/models/library.py`、`O/models/garment_generation.py`、`O/security/security.xml`、`O/security/ir.model.access.csv`。测试 `O/tests/test_patrol_usage.py`。

**依赖接口**　_patrol_lineage、_library_plan_payload、_clone_library_targets、garment.request

**交付接口**　Case._patrol_record_plan(plan:object,usage_id:int|None=None)->int，_patrol_backfill(after_id:int,limit:int=200)->dict 返回 cursor、done、unresolved，_patrol_history(target:dict)->dict 返回 groups、digests、unresolved。

- [ ] 写失败用例 `TestPatrolUsage.test_partial_manual_history_survives_reimport`，在测试夹具中构造并执行下列断言所对应的场景。

```python
def test_partial_manual_history_survives_reimport(self):
    self.assertEqual(backfill_twice_count,1)
    self.assertIn(single_target_digest, blue["digests"])
    self.assertNotIn(chart_digest, blue["digests"])
    self.assertFalse(pink["groups"])
    self.assertTrue(uncertain["unresolved"])
```

- [ ] 运行 `patrol_orm_suite`，确认以上用例因缺少本任务接口或预期行为而失败。
- [ ] 创建受保护的 patrol.usage，按计划唯一，保留自动尝试、手动来源及预占。两个手工入口在同一建计划事务登记。按 artifact ID 小批回填 garment_swap，利用克隆原图关联及摘要重建目标集合，跳过服装参考和尺码表。无法证明归属时标记相关商品。保存每公司进度，Worker 在对该公司分配前完成历史回填，新旧重叠幂等。
- [ ] 重跑 `patrol_orm_suite`，目标用例和已有回归均通过。
- [ ] 核对差异并提交本任务。

```bash
git add -- "$O/models/patrol_usage.py" "$O/models/library.py" "$O/models/garment_generation.py" "$O/security/security.xml" "$O/security/ir.model.access.csv" "$O/tests/test_patrol_usage.py" "$O/models/__init__.py" "$O/tests/__init__.py"
git diff --cached --check && git commit -m "feat: index historical garment plans by variant and target identity"
```

### Task 11　同类别整组分配与并发预占

**文件**　新增 `O/domain/patrol_allocation.py`、`O/models/patrol_allocation.py`。修改 `O/models/patrol_dispatch.py`、`O/models/patrol_usage.py`、`O/models/patrol_scan.py`。测试 `T/test_patrol_allocation.py`、`O/tests/test_patrol_allocation.py`。

**依赖接口**　_patrol_history、_patrol_reference、_library_summaries、product.facts 及 CATEGORY_CODES

**交付接口**　rank_groups(groups:list[dict],history:dict)->list[dict]，Case._patrol_candidates(line:Line,*,preview:bool)->list[dict]，_patrol_reserve(line:Line)->int|None 返回 usage_id，workbench_patrol_category(line_id:int,code:str,rev:int,key:str)->dict。

- [ ] 写失败用例 `TestPatrolAllocation.test_balanced_reservation`，在测试夹具中构造并执行下列断言所对应的场景。

```python
def test_balanced_reservation(self):
    self.assertEqual(sorted(counts.values()),[3]*20+[4]*10)
    self.assertEqual(len(assignments),100)
    self.assertFalse(overlap_group in allowed_groups)
    self.assertEqual((winners, manual_and_auto_duplicates),(1,0))
    self.assertEqual(exhausted_reason,"waiting_library")
```

- [ ] 运行 `patrol_unit_suite test_patrol_allocation && patrol_orm_suite`，确认以上用例因缺少本任务接口或预期行为而失败。
- [ ] 取明确事实编码，缺失时执行阶段只补 product.facts，通用 set、冲突等进入待分类，允许编辑者纠正并留痕。查全公司全部平台未归档有效组，排除缺图、超容量、重收录、部分重复。按可选组少者优先，排序键为本轮次数、近 30 天用量含其他预占、销量降序、评分降序、稳定组键，缺值排后。预览仅模拟。分配事务更新同公司类别的共享版本以串行化，冲突在新事务重算。手工提交也检查在途占用。提交预占后才派发。 统一锁顺序为商品、变体明细、类别、使用记录。纯逻辑测试断言在混入其他类别后仍仅选精确类别的原有 30 组。 用两条不同策略同时预占同一变体，验证只有一个成功，预览前后 usage 数不变。对 100 个无历史目标和 30 个全可用组断言分布。
- [ ] 重跑 `patrol_unit_suite test_patrol_allocation && patrol_orm_suite`，目标用例和已有回归均通过。
- [ ] 核对差异并提交本任务。

```bash
git add -- "$O/domain/patrol_allocation.py" "$O/models/patrol_allocation.py" "$O/models/patrol_dispatch.py" "$O/models/patrol_usage.py" "$O/models/patrol_scan.py" "$T/test_patrol_allocation.py" "$O/tests/test_patrol_allocation.py" "$O/models/__init__.py" "$O/tests/__init__.py"
git diff --cached --check && git commit -m "feat: balance whole bestseller groups without repeating variant history"
```

### Task 12　整组生成、重放和质检汇总

**文件**　新增 `O/models/patrol_generation.py`。修改 `O/models/garment_generation.py`、`O/models/patrol_dispatch.py`、`O/models/patrol_usage.py`。测试 `O/tests/test_patrol_generation.py`。

**依赖接口**　_patrol_resolve_inputs、_patrol_reserve、_freeze_garment_plan、_create_image_tasks、_patrol_record_plan

**交付接口**　Case._patrol_generate(line:Line,usage:Usage)->dict 返回 generation_plan_id、task_ids，_patrol_collect(line:Line)->dict 返回 slots、failed、skipped、pending、state。

- [ ] 写失败用例 `TestPatrolGeneration.test_crash_after_commit_and_rebind`，在测试夹具中构造并执行下列断言所对应的场景。

```python
def test_crash_after_commit_and_rebind(self):
    self.assertEqual(first["generation_plan_id"],replay["generation_plan_id"])
    self.assertEqual(len(set(task_ids)),len(all_indices))
    self.assertEqual(frozen["version_id"],old_version)
    self.assertEqual(changed_binding_state,"needs_review")
    self.assertEqual(chart_count,1)
```

- [ ] 运行 `patrol_orm_suite`，确认以上用例因缺少本任务接口或预期行为而失败。
- [ ] 以尝试 UUID 查 garment.request，超时查原计划。提交前重验目标、版本、绑定和完整摘要，图库与快照只选其一。共用原服装选图提交逻辑，不复制 image.generate 协议。只有明确未派发才可释放预占。计划落库就算已用。按目标顺序合并任务重试和尺码表，延续质检和图片 Worker。未知未结束不能通过，全部失败不可审批。已失效绑定暂停；普通版本更新不改原计划。
- [ ] 重跑 `patrol_orm_suite`，目标用例和已有回归均通过。
- [ ] 核对差异并提交本任务。

```bash
git add -- "$O/models/patrol_generation.py" "$O/models/garment_generation.py" "$O/models/patrol_dispatch.py" "$O/models/patrol_usage.py" "$O/tests/test_patrol_generation.py" "$O/models/__init__.py" "$O/tests/__init__.py"
git diff --cached --check && git commit -m "feat: resume frozen image generation and aggregate QC results"
```

### Task 13　可编辑审批清单与一次确认

**文件**　新增 `O/models/patrol_review.py`。修改 `O/models/image_publish.py`、`O/models/workbench.py`、`O/models/patrol_run.py`。测试 `O/tests/test_patrol_review.py`。

**依赖接口**　_patrol_collect、_patrol_reference、workbench_image_plan_propose、workbench_confirm、collect_preflight

**交付接口**　workbench_patrol_review(line_id:int)->dict，workbench_patrol_save_draft(line_id:int,slots:list[dict],rev:int,key:str)->dict，workbench_patrol_approve(line_id:int,digest:str,accept_partial:bool,rev:int,key:str)->dict，workbench_patrol_redo/skip(line_id:int,rev:int,key:str)->dict。_patrol_scope(line:Line)->dict 提供只读范围。

- [ ] 写失败用例 `TestPatrolReview.test_final_sequence_is_the_confirmed_proposal`，在测试夹具中构造并执行下列断言所对应的场景。

```python
def test_final_sequence_is_the_confirmed_proposal(self):
    self.assertEqual(task_order,[33,11])
    self.assertEqual(chart_indices,[1])
    self.assertEqual(proposal_without_chart["desired_value"],[image33,image11])
    self.assertEqual((confirmation_count, platform_writes),(1,0))
    self.assertEqual(double_click,receipt)
```

- [ ] 运行 `patrol_orm_suite`，确认以上用例因缺少本任务接口或预期行为而失败。
- [ ] 从原预检抽取无写入的范围检查。列表按审批状态跨批次分页。保存草稿和批准时校验权限、版本、scope、绑定和质检，拒绝重复、空组、外部附件、尺码表主图及未确认的部分成功。显式传 source_charts，删除最后一张表时传 []。最终有序子集一次建 proposal，锁内确认，记录审批人、摘要、批准状态，旧请求失效。驳回保留旧 usage，重验最新资格并换组；跳过只结束本轮。 断言删除、指定主图及乱序结果与审批摘要完全一致，批准后禁止原工作台入口绕过巡检发布开关或未决状态。
- [ ] 重跑 `patrol_orm_suite`，目标用例和已有回归均通过。
- [ ] 核对差异并提交本任务。

```bash
git add -- "$O/models/patrol_review.py" "$O/models/image_publish.py" "$O/models/workbench.py" "$O/models/patrol_run.py" "$O/tests/test_patrol_review.py" "$O/models/__init__.py" "$O/tests/__init__.py"
git diff --cached --check && git commit -m "feat: approve an exact ordered image manifest once"
```

### Task 14　巡检管理与进度页面

**文件**　新增 `S/patrol_panel.js`、`S/patrol_panel.xml`、`S/patrol.scss`。修改 `S/workbench.js`、`S/workbench.xml`、`O/__manifest__.py`、`O/models/patrol_scan.py`。测试 `T/test_patrol_ui.mjs`。

**依赖接口**　任务 4 的策略 RPC、任务 7 的 runs/lines、任务 11 的 category

**交付接口**　PatrolPanel 组件 props 为 shopId:number、onReview:Function。workbench_patrol_lines 在 run_id 为空时按店铺汇总，支持状态、商品筛选，返回 rows、total、page、counts。

- [ ] 写失败用例 `patrol_preview_is_read_only_and_store_scoped`，在测试夹具中构造并执行下列断言所对应的场景。

```javascript
test('patrol_preview_is_read_only_and_store_scoped', async () => {
  assert.deepEqual(defaults,[15,3,14,"any","02:00"]);
  assert.equal(rpcMethods.includes("workbench_patrol_run"),false);
  assert.deepEqual(counts,[2,1,1]);
  assert.equal(visibleOldStoreRows,0);
});
```

- [ ] 运行 `patrol_node_suite`，确认以上用例因缺少本任务接口或预期行为而失败。
- [ ] 新增“自动换图巡检”。按原型接入策略管理、预览、启用后立即运行选项、暂停恢复、历史、逐 SKU 明细、分类纠正及异常。用蓝粉样例断言三态命中数。显示订单时间窗和两类图片来源、扫描与下游进度。切店和销毁时清轮询和旧响应。身份不完整的店铺不能启用。
- [ ] 重跑 `patrol_node_suite`，目标用例和已有回归均通过。
- [ ] 核对差异并提交本任务。

```bash
git add -- "$S/patrol_panel.js" "$S/patrol_panel.xml" "$S/patrol.scss" "$S/workbench.js" "$S/workbench.xml" "$O/__manifest__.py" "$O/models/patrol_scan.py" "$T/test_patrol_ui.mjs"
git diff --cached --check && git commit -m "feat: preview and manage shop image patrols"
```

### Task 15　逐变体审批交互

**文件**　新增 `S/patrol_review.js`、`S/patrol_review.xml`。修改 `S/workbench.js`、`S/workbench.xml`、`S/patrol.scss`、`O/__manifest__.py`。测试 `T/test_patrol_ui.mjs`、`O/tests/test_patrol_browser.py`。

**依赖接口**　workbench_patrol_lines、任务 13 的审批 RPC、workbench_helpers.js 的 moveSelection

**交付接口**　PatrolReviewPanel 组件 props 为 shopId:number、lineId?:number。orderedSlots(slots:object[],action:object):object[] 保持稳定槽位标识。

- [ ] 写失败用例 `TestPatrolBrowser.test_reorder_and_approve_once`，在测试夹具中构造并执行下列断言所对应的场景。

```python
def test_reorder_and_approve_once(self):
    self.assertEqual(ordered_ids,[33,11])
    self.assertEqual(actual_chart_count,0)
    self.assertEqual(approved_count,1)
    self.assertEqual(write_requests,0)
```

- [ ] 运行 `patrol_node_suite && patrol_orm_suite --http --browser`，确认以上用例因缺少本任务接口或预期行为而失败。
- [ ] 新增“换图审批”。参考 WorkbenchBrowserCase 接入 HttpCase，展示原图、公司图库或快照引用、爆款构图、生成图、版本变化、影响范围和部分失败。支持整组、拖拽、键盘前后移、指定主图、删除、恢复、驳回、跳过。“通过并发布到 ×× 店铺”发送一次带摘要请求，关闭页面不派发写 RPC。写开关关闭时明确显示等待。 标注 optimization_browser，在浏览器中实际操作并在服务端断言清单和写入次数。
- [ ] 重跑 `patrol_node_suite && patrol_orm_suite --http --browser`，目标用例和已有回归均通过。
- [ ] 核对差异并提交本任务。

```bash
git add -- "$S/patrol_review.js" "$S/patrol_review.xml" "$S/workbench.js" "$S/workbench.xml" "$S/patrol.scss" "$O/__manifest__.py" "$T/test_patrol_ui.mjs" "$O/tests/test_patrol_browser.py" "$O/tests/__init__.py"
git diff --cached --check && git commit -m "feat: review and reorder generated variant images in Owl"
```

### Task 16　按批准目标后台发布

**文件**　新增 `O/models/patrol_publish.py`。修改 `O/models/image_publish.py`、`O/models/patrol_dispatch.py`。测试 `O/tests/test_patrol_publish.py`。

**依赖接口**　_patrol_scope、workbench_image_publish_preview/start/reserve/dispatch、image.publication.target.fence

**交付接口**　Case._patrol_publish_step(line:Line)->dict 返回 state、publication_id、code，_patrol_scope_matches(approved:dict,live:dict,verified:list[dict])->bool。

- [ ] 写失败用例 `TestPatrolPublish.test_siblings_serialize_and_preserve_other_skus`，在测试夹具中构造并执行下列断言所对应的场景。

```python
def test_siblings_serialize_and_preserve_other_skus(self):
    self.assertEqual(after_pink["blue"],verified_blue)
    self.assertEqual(after_pink["pink"],ordered_pink)
    self.assertEqual(non_image_diff,{})
    self.assertEqual((foreign_change_writes,disabled_writes),(0,0))
    self.assertEqual(published_effects,2)
```

- [ ] 运行 `patrol_orm_suite`，确认以上用例因缺少本任务接口或预期行为而失败。
- [ ] 以审批人及唯一公司、店铺上下文核验在职、编辑、writer、卖家、在售、变体和快照。共同父商品沿用现有互斥，兄弟组变化须与核验后的发布证据相符，重算容量。拒绝外部变化、跨站点和容量不足。使用最终 proposal 全选，组内选一个已核验 SKU 定位并验证完整成员。start、reserve 和 dispatch 每步独立推进，提交 nonce 后释放行锁，派发前复核开关与凭证。仅 published 触发效果和换图时间。测试无规格、删排、同父串行和页面关闭。 从原发布入口按 proposal_id 定位巡检单。普通手工方案保留原行为，巡检方案仅允许受保护的后台入口启动和推进，不能信任 RPC 的 context 标志。
- [ ] 重跑 `patrol_orm_suite`，目标用例和已有回归均通过。
- [ ] 核对差异并提交本任务。

```bash
git add -- "$O/models/patrol_publish.py" "$O/models/image_publish.py" "$O/models/patrol_dispatch.py" "$O/tests/test_patrol_publish.py" "$O/models/__init__.py" "$O/tests/__init__.py"
git diff --cached --check && git commit -m "feat: drive verified image publication under the approving user"
```

### Task 17　未知结果、失权与安全结案

**文件**　新增 `O/models/patrol_recovery.py`。修改 `O/models/patrol_publish.py`、`O/models/image_publish.py`、`O/models/patrol_dispatch.py`、`S/patrol_review.js`、`S/patrol_review.xml`。测试 `O/tests/test_patrol_recovery.py`。

**依赖接口**　_patrol_publish_step、workbench_image_publish_reconcile、workbench_image_publish_abandon

**交付接口**　Case._patrol_reconcile(line:Line)->dict，workbench_patrol_resolve(line_id:int,action:str,reason:str,rev:int,key:str)->dict，action 限 verify、close_unapplied。

- [ ] 写失败用例 `TestPatrolRecovery.test_crash_after_dispatch_never_resends`，在测试夹具中构造并执行下列断言所对应的场景。

```python
def test_crash_after_dispatch_never_resends(self):
    self.assertEqual((calls_at_179s,readbacks_at_180s),(0,1))
    self.assertEqual(duplicate_writes,0)
    self.assertEqual(original_actor,publication.actor_id)
    self.assertTrue(partial_parent_locked)
    self.assertFalse(revoked_can_publish)
```

- [ ] 运行 `patrol_node_suite && patrol_orm_suite`，确认以上用例因缺少本任务接口或预期行为而失败。
- [ ] 模拟崩溃在 reserve 前后、已标记发送和收到回执后。180 秒保护内不核对仍在途请求。未知上传无图片 ID 需人工确认，原发布人仅在未绑定时可放弃。对失权加入同公司且有店铺写权限的系统管理员只读核验入口，禁止改 actor 或代发，记录证据与操作者。未生效且无在途才可关闭并重新审批；部分生效保持互斥。急停后仍可核对。
- [ ] 重跑 `patrol_node_suite && patrol_orm_suite`，目标用例和已有回归均通过。
- [ ] 核对差异并提交本任务。

```bash
git add -- "$O/models/patrol_recovery.py" "$O/models/patrol_publish.py" "$O/models/image_publish.py" "$O/models/patrol_dispatch.py" "$S/patrol_review.js" "$S/patrol_review.xml" "$O/tests/test_patrol_recovery.py" "$O/models/__init__.py" "$O/tests/__init__.py"
git diff --cached --check && git commit -m "feat: reconcile uncertain patrol writes without duplicate dispatch"
```

### Task 18　隔离验收与运行交付

**文件**　新增 `W/patrol_launchd.py`、`O/PATROL.md`。修改 `W/patrol_worker.py`、`T/run_optimization_odoo.py`。测试 `O/tests/test_patrol_e2e.py`、`T/test_patrol_worker.py`。

**依赖接口**　任务 5 的 Worker、任务 4–17 的业务入口和两项功能开关

**交付接口**　build_plist(root:Path,role:str)->bytes，模拟扫描、生成回执、审批、核验、次日重跑的 TestPatrolE2E；交付启停及恢复手册。 为现有隔离测试器增加 --patrol-upgrade BASE_REF，传入 Git 基线引用。

- [ ] 写失败用例 `TestPatrolE2E.test_two_shops_close_browser_and_repeat`，在测试夹具中构造并执行下列断言所对应的场景。

```python
def test_two_shops_close_browser_and_repeat(self):
    self.assertEqual((bound_targets,shared_garments),(3,1))
    self.assertEqual((eligible,processed),(100,100))
    self.assertEqual(writes_before_approval,0)
    self.assertEqual(verified_after_browser_close,1)
    self.assertEqual(repeat_within_interval,0)
```

- [ ] 运行 `patrol_unit_suite test_patrol_worker && patrol_node_suite && patrol_orm_suite --http --browser`，确认以上用例因缺少本任务接口或预期行为而失败。
- [ ] 参考 screening_launchd.py 生成独立角色配置，使用独立锁、日志及数据库目标校验。只测试 plist 内容，禁止实际加载。用临时库、模拟时钟、伪平台及本地图片跑两店、三目标、百变体与两轮闭环，核对旧手动路径。记录完整性、积压、失败、使用分布和试点核对清单。写明备份、关闭发布、只读核对、停新调度与回退步骤。 百变体用例独立于三目标绑定夹具，分别断言，approval 后仅批准其中一组。 升级测试只在脚本临时集群中进行，用 git archive 从指定基线取 deploy/mercado/addons 先安装并创建旧版数据，关闭首个进程，再切到工作树插件路径，在同一临时库升级并核验。保持网络禁用和临时目录清理。
- [ ] 重跑 `patrol_unit_suite test_patrol_worker && patrol_node_suite && patrol_orm_suite --http --browser`，目标用例和已有回归均通过。
- [ ] 核对差异并提交本任务。

```bash
git add -- "$W/patrol_launchd.py" "$O/PATROL.md" "$W/patrol_worker.py" "$T/run_optimization_odoo.py" "$O/tests/test_patrol_e2e.py" "$T/test_patrol_worker.py" "$O/tests/__init__.py"
git diff --cached --check && git commit -m "test: verify isolated patrol lifecycle and document operations"
```

## 交付检查和试点顺序

- [ ] 从空白临时库验证安装和新增权限。另用相同网络隔离的临时库先安装基线，再升级到开发版本。核对历史手工方案、发布单和图库记录数量及内容未变，新开关关闭，绑定表为空时仍能识别唯一同源记录。回填两次，第二次新增使用记录数为 0。
- [ ] 在仓库根目录运行以下组合。保留各组测试计数和失败日志。新旧筛选、素材来源、图片计划、工作台和隔离平台均应通过。断言平台模拟器只收到已批准的目标图片请求。

```bash
patrol_unit_suite test_auto_screen test_effects test_image_batch_plan test_screening_resume test_screening_worker test_patrol_target test_patrol_worker test_patrol_filter test_patrol_allocation
(cd deploy/mercado && "$PY" -B -m unittest optimization_worker.tests.test_garment_color optimization_worker.tests.test_garment_collect)
patrol_node_suite
patrol_orm_suite --http --browser
patrol_orm_suite --patrol-upgrade 8f4a1e815
git diff --check e6f87fbc4..HEAD
git status --short
```

- [ ] 核对验收证据。两店三绑定、同款双色断码、100 个变体 30 组、后台断点续跑、撤权、跨站阻止、双击、未知结果和次轮参考来源各有独立用例。完整变更审阅通过后交付开发分支及测试报告。

**生产试点另行执行**　开发验收不自动触发正式操作。获得部署指令后备份数据库与服务配置，先停新调度和新写入，升级插件，核对回填及异常范围。先对 1584 做只读预览并抽查，再在明确的试点范围验证生成及人工批准，核对所有同款 SKU 后启用全店。回退先关新写入与调度，保留只读核对和历史。已发布图片需要单独审批恢复，不能通过回退代码撤销。

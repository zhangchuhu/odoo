# 商品优化工作台批量查询实施方案

> 2026 年 12 月 15 日 15:28（北京时间）已部署。基线为 `309dc9185`，发布代码为 `2f7337fd3`。SQL 次数达标，公网登录后的整页耗时待实测。

**目标**　在现有 Mac Odoo、腾讯云 PostgreSQL 和 SSH 隧道上，减少商品列表和批次筛选每页的数据库往返，保持业务返回值和权限一致。

**架构**　沿用两条现有 RPC。先确定本页有权查看的记录，再按页集中读取图片索引、价格、销量、库存，最后在内存按原顺序组装。映射只存活于本次请求。

**技术栈**　Odoo 19、Python 3.13、PostgreSQL 16、Odoo ORM、TransactionCase、Node 测试。

**依据**　[迁移设计中的性能目标](../specs/2026-12-13-mercado-cvm-postgresql.md)和[切换验收记录](2026-12-13-mercado-cvm-cutover.md)。本轮范围以用户选择的批量查询为准。

## 上线验收记录

生产抽测使用 Mac 上的 Odoo shell，经现有隧道访问腾讯云 PostgreSQL，事务只读。下表取本次发布前后同一组方法的耗时中位数。前四组各测两次，第二页和详情各一次。概览加筛选在同一事务内依次调用，用于估算后端开销。浏览器连接两次超时，未取得已登录生产页面的网络、图片下载和渲染耗时。生产样本不足以评估 P95。

| 场景 | SQL 前 → 后 | 服务端秒数前 → 后 |
|---|---:|---:|
| 全部批次首页 20 条 | 137–139 → 25–27 | 8.47 → 2.50 |
| #115 四个颜色 | 40 → 25 | 2.05 → 2.23 |
| #80 筛选结果 | 147–148 → 17–18 | 7.72 → 1.73 |
| #80 概览加筛选 | 160 → 30 | 8.85 → 2.75 |
| 第二页 | 128 → 25 | 10.56 → 1.60 |
| 详情 #355 | 28 → 28 | 2.03 → 1.87 |

#115 的四条记录顺序为 355、354、353、352。同期单次 SELECT 1 探测耗时中位数从 47.15 增至 71.25 毫秒，网络和数据库往返波动可能抵消查询数的收益。该批次尚未证实线上提速。前五组完整返回值摘要相同。详情跨时间对照有主机心跳变化，在同一只读事务中切换旧、新读取方法，完整返回值相同。

隔离库取自 12 月 13 日迁移备份，使用相同业务日期和快照，预热一次再测 30 次。四组均无失败，六个场景前后返回值摘要均一致。下表为本机隔离库结果，不含云端往返。

| 场景 | SQL 前 → 后 | 优化后 P50 / P95 / 最大值（毫秒） |
|---|---:|---:|
| 首页 | 137 → 25 | 32.9 / 34.3 / 34.3 |
| #115 | 40 → 25 | 6.8 / 7.3 / 8.3 |
| #80 | 147 → 17 | 10.1 / 10.4 / 10.4 |
| #80 概览加筛选 | 160 → 30 | 13.9 / 15.3 / 16.2 |

四项实施提交依次为 `f21e93f00`、`9c9b622ad`、`397c1ce69`、`13e442115`。独立审查后以 `2f7337fd3` 补充历史异常标识的隔离处理及权限、重复行和图片范围测试。Odoo 266 项（含 10 项浏览器用例）和 Node 93 项通过。Mac Web 服务重启后健康检查、登录页及三项前端资源均返回 HTTP 200。未修改数据库结构、网络配置或加载提示。

## 一、设计阶段基线和验收目标

12 月 15 日只读测量。时间为服务端方法耗时，不含浏览器下载图片和渲染。单次结果不能代表 P95。

| 场景 | 设计时 SQL | 设计时耗时 | 拟验收 SQL 上限 |
|---|---:|---:|---:|
| 全部批次首页，20 条 | 137 | 19.91 秒 | 30 |
| #115，MLM4123263636 的 4 个颜色 | 42 | 6.80 秒 | 30 |
| 自动筛选结果，日志中的一次调用 | 149 | 18.78 秒 | 30 |

首页的销量和库存 67 次、价格 33 次、图片 18 次，合计 118 次、17.56 秒。剩余约 19 次只作为估算起点。目标把这 118 次压到 5～9 次，优先争取整页 20～25 次。相同授权、相同店铺集合和同类数据下，从 1 行扩到 20 行，SQL 增量不超过 3 次。单独记录冷启动和新增店铺带来的权限检查。

- **正确性**　同用户、公司上下文、冻结数据和业务日期下，两条 RPC 的完整返回值一致，列表顺序、缺省值、总数和分页逐项比较。
- **速度**　每场景预热一次后测 30 次，统计 P50、P95、最大值、SQL 次数和失败数。P95 目标 ≤ 3 秒，失败数 0。批次页另测从点击到两条 RPC 完成总耗时。逐个请求达标不代表整页达标。
- **可行性**　两组简单查询的平均往返约 111 和 188 毫秒。按 25 次串行估算，单往返成本合计约 2.78～4.70 秒，另有传输和计算。高延迟时 3 秒可能无法达到。分别报告查询数和耗时，未达标不宣布完成性能验收。

## 二、边界和重点风险

所有模块路径相对于 `deploy/mercado/addons/meli_optimization/`。不改数据库结构、索引、前端交互、分页大小、同步写入、任务和部署位置。不请求美客多或 COS，不拉图片二进制，不启用跨请求缓存。生产仅做只读度量，功能测试用项目自带临时库。

| 风险 | 必须保留的行为 | 测试归属 |
|---|---|---|
| 同商品跨店、跨公司或卖家身份变化 | 返回空价格和空指标，不泄漏其他主体数据 | 任务 1 |
| 同商品有多个颜色及尺码 | 同款价格可复用，销量按站点变体归属，库存按范围隔离 | 任务 2 |
| 七天数据缺失、真实零销量、未分配订单 | 缺失与零分开，保留未分配数量和时区口径 | 任务 2 |
| 图片引用乱序、重复或指向其他商品 | 只保留本记录合法图片，保留原顺序及重复项 | 任务 3 |
| 历史批次只有已存在的商品或变体已改变 | 按筛选明细展示，保留冻结库存，不能跨变体补图或补销量 | 任务 4 |

## 三、执行环境

在开发工作树根目录执行。下文每个提交前均运行 `git diff --check`，仅暂存该任务文件。测试阶段不合并到运行分支。

```bash
git status --short --branch
git rev-list --left-right --count HEAD...19.0
M=deploy/mercado/addons/meli_optimization
run_mercado_orm_tests() {
  .venv/bin/python deploy/mercado/tests/run_optimization_odoo.py
}
run_mercado_orm_tests
```

记录版本和初始测试结果。运行器新建独立 PostgreSQL 临时集群并在结束后清理。若两分支已分叉，先核对差异，不覆盖已有修改。每项使用同一命令先复现失败再验证通过。

## 四、分步实施

约定 `cases` 是当前用户可见的 Odoo 商品记录集，`payloads`、`bindings` 和各读取结果均用整数 case_id 作键。每项的测试和实现一起独立提交，例如任务 1 通过后执行以下命令。其他任务按各节列出的文件和提交信息替换。

```bash
git diff --check
git add -- "$M/models/product_prices.py" "$M/models/workbench.py" "$M/tests/test_product_prices.py"
git commit -m "perf: batch authorized workbench price reads"
```

### 任务 1　统一页面上下文，批量校验店铺并读取价格

文件为 `models/product_prices.py`、`models/workbench.py`、`tests/test_product_prices.py`。复用 ProductPrices 的普通用户、授权店铺和价格样本。

- [x] 新增 `test_page_prices_exact_identity_and_bounded_reads`。同一商品建两店不同报价，覆盖无 shop_id 的历史记录、同名歧义、无读权限、卖家不匹配、缺少买家价、最后成功后又失败。逐条比较新结果与旧 `_local_product_prices`。断言 20 行没有 20 次按名称查店。
- [x] 运行 `run_mercado_orm_tests`，确认失败点为新方法缺失。
- [x] 在 workbench.py 中保存原授权集合 `cases`，用 `cases.browse(page_ids)` 一次构造本页记录集，批量预取 company_id、shop_id、variant_item_id、collection。沿用现有最新快照映射，不在行循环里重新 browse 单条。保留筛选、计数、任务和分页逻辑。
- [x] 在 product_prices.py 增加 `_page_bindings(cases, payloads) -> dict[case_id, (shop, item)]`。payloads 为 case_id 到快照字典的映射。已绑定店铺用原用户批量检查读权限，未绑定的按公司、MLM、精确名称一次查齐，按三元组分组且仅接受唯一结果。提取复用 `_price_binding` 的身份校验，保持 sync=True 路径。显式绑定不可读时禁止改按名称查找。逐行跳过原方法允许的 AccessError 和 ValidationError，其他异常透传。
- [x] 增加 `_page_prices(bindings) -> dict[case_id, summary]`。先校验后沿用原受限 sudo。用 `from odoo.fields import Domain` 和 `Domain.OR` 合并每组公司、店铺、站点、卖家以及该组 item_id 集合，限定 scope=item。一次 search_fetch 取分组键、kind、scope、evidence、success_at、attempt_at、reason，调用原 `_summary()`。按完整身份和 kind 回填。空集合直接返回，行缺省 `{'listing': {}, 'buyer': {}}`。
- [x] 在 `workbench_overview` 中使用批量价格，保留 bindings 给任务 2。重新运行 `run_mercado_orm_tests`，核对价格与详情一致。提交 `perf: batch authorized workbench price reads`。

### 任务 2　合并七天销量与最新库存

文件为 `models/list_metrics.py`、`models/workbench.py`、`tests/test_product_prices.py`。输入为任务 1 的 bindings 和 payloads。

- [x] 新增 `test_page_metrics_by_variant_and_day` 和 `test_page_metrics_latest_valid_stock`。同商品 4 色、不同尺码，分别断言 6 天缺数为 None、7 天全零为 0、unassigned 保留、最新 partial 不覆盖较早 ok、缺库存回退到快照、日期以站点昨天为截止。覆盖最新日期和最大记录 ID 不一致。与原 `_list_metrics` 逐字段比对。
- [x] 运行 `run_mercado_orm_tests` 确认失败。新增 `_page_metrics(bindings, payloads, *, include_stock=True) -> dict[case_id, metrics]`。无效身份返回空指标，不进入 sudo 查询。
- [x] 每店复用一次 `_list_window`，只查 policy_version=2、state=ok、source=orders、scope=listing 及各店对应七天。精确公司、店铺、商品和日期的组合域一次 search_fetch 读取 values。按公司、店铺、商品分组，再按各行 variant_scope 调用 `weekly_sales`。不直接把整款销量复制到颜色。
- [x] 库存先按每行 `stock_scope` 去重。用精确匹配的公司、店铺、商品、scope 组合限定 source=stock、policy_version=2、state=ok。用 ORM `_read_group` 按四元组取 `day:max`，再按每组对应的最大日期合成精确域一次 search_fetch 读 values、pulled_at。不得限定七天或按最大 id 取代最大日期。复用现有 stock_snapshot、stock_at、available_quantity 回退。include_stock=False 时完全跳过库存读取。
- [x] 接入概览，确保循环内不再调用单行指标方法。运行 `run_mercado_orm_tests`，确认价格和销量共用同一份绑定，销量与库存合计通常 3 次主查询。提交 `perf: batch seven-day sales and variant inventory`。

### 任务 3　按页读取图片索引，锁定首页查询预算

文件为 `models/workbench.py`、`tests/test_workbench.py`。保留图库和商品详情使用的 `_wb_source_images` 单行接口。

- [x] 新增 `test_page_images_keep_order_and_case_scope`，覆盖字符串和数字 ID、重复、错公司、错商品、非图片、空快照和非法引用。断言输出与原方法完全一致，包含 URL。新增 `test_full_overview_query_budget`，用可读的真实测试店铺、含图片、报价和七日数据的 21 个样本，覆盖第 1 页 20 条和第 2 页 1 条。已有 12 条简化记录的测试不能替代此测试。
- [x] 运行 `run_mercado_orm_tests` 确认当前查询超预算。新增 `_page_source_images(cases, payloads) -> dict[case_id, list]`。按旧规则收集每行引用，合并去重查询。原用户 ORM 只读取 id、case_id、company_id，限定原有 PNG、JPEG、WebP 类型。按公司、记录、图片 ID 三元组校验，按快照引用顺序重建，保留重复项。零引用不发查询。
- [x] 在 workbench.py 增加 `_page_display(cases, payloads, *, include_stock=True) -> dict[case_id, dict]`，组合三个批量方法返回 source_images、prices、metrics。概览只为 visible_rows 调一次，保留原商品链接生成。空页不触发补充查询。概览原有跨页搜索和任务过滤顺序保持不变。
- [x] 按下方计数法复测，所有断言通过后提交 `perf: assemble workbench rows from page-level image and metric maps`。

### 任务 4　批次筛选复用批量结果

文件为 `models/screening_results.py`、`models/workbench.py`、`tests/test_screening.py`。保留现有 screening.line 分页、历史快照语义、诊断和读取规则。

- [x] 扩展 `test_result_list_reuses_exact_variant_and_freezes_each_observation`，将第 36 行附近对两个旧单行函数的 mock 改为可验证的测试价格和七日记录，保留原有断言。新增 `test_screening_page_query_budget_and_mismatch`，覆盖 20 条、同一记录重复出现、无权读取、未解析、商品不符、同商品变体不符、本批新建为零但已有命中。运行 `run_mercado_orm_tests` 确认成本或结果测试失败。
- [x] 从 workbench.py 提取 `_latest_snapshots_by_case(cases) -> dict[case_id, snapshot]`，沿用按 case_id 分组取 id:max 并批量预取 payload。筛选页只对既有 visible_cases 执行，不能使用 sudo 的筛选行扩大商品可见范围。
- [x] 按商品 ID 匹配的可见记录调用一次 `_page_display(..., include_stock=False)`。把 `_screening_row_display` 改为接收已取出的 payload 和 display，按每一条 line 单独判断 variant_ids。商品不匹配返回原缺省值。同商品不同变体只显示允许的刊登价和无变体链接。完全匹配才显示首图和 weekly_sales 原字段子集，保留原图 URL 回退顺序。筛选库存只取 line.stock 和 stock_known，不得写入或覆盖历史数据。
- [x] 比较空筛选、existing、created、大小写搜索、第二页、失去权限和已归档场景。运行 `run_mercado_orm_tests`，确认组装每行时 SQL 增量为 0，提交 `perf: batch screening snapshots and reuse workbench display reads`。

## 五、复测和发布

### 隔离回归

- [x] 在现有 TransactionCase 中复用下列计数方式。先在同一测试用户下预热权限和模型缓存。对 1、4、20 条各构造独立样本或筛选条件。先 flush 再清 ORM 数据缓存，计数区间只含被测方法，不含建样本和参考结果计算。

```python
def measure(call):
    self.env.flush_all()
    self.env.invalidate_all(flush=False)
    before = self.env.cr.sql_log_count
    result = call()
    return result, self.env.cr.sql_log_count - before

page, queries = measure(lambda: self.ui.workbench_overview('', 0, batch_id))
self.assertEqual(page['total'], 21)
self.assertEqual(len(page['rows']), 20)
self.assertLessEqual(queries, 30)
```

- [x] 在已有普通用户、只读用户、跨公司样本上比较新旧数据。对相同样本用旧单行方法生成参考结果，另用固定期望验证权限和零值，不把新逻辑当作自己的预期值。执行以下命令，退出码均为 0，检查无意外跳过的相关测试。

```bash
.venv/bin/python deploy/mercado/tests/run_optimization_odoo.py --http
node --test deploy/mercado/tests/test_workbench_actions.mjs deploy/mercado/tests/test_workbench_ui.mjs
git diff --check 309dc9185..HEAD
git diff --stat 309dc9185..HEAD
```

### 同环境只读性能对照

- [x] 使用同一份经授权的隔离快照、同一用户和站点日期，在改动前后各跑一轮。先在实际运行版本采集基线。受控环境可用下列脚本复核云端时延，禁止将测试库初始化命令指向生产。脚本默认每组只抽测 2 次并隐藏 P95。在隔离快照上改用该实例的配置、路径、库名和独有的集群身份断言，将 rounds 改为 30，确认样本与生产快照同日且店铺时区未跨日。运行前确认配置中 addons_path 指向正在测的代码版本，不能在开发目录里误测运行分支。以下命令从 Mac 运行目录执行，仅测已安装版本。未使用浏览器登录身份，权限验证仍以隔离用户测试为准。

```bash
cd /Users/hugo_1/Workspace/PythonProject/odoo
PYTHONPATH=deploy/mercado .venv/bin/python odoo-bin shell -c .local/odoo.conf -d mercado --no-http --max-cron-threads=0 --log-level=error <<'PY'
import math, statistics, time
cr = env.cr
cr.rollback()
cr.execute('SET TRANSACTION READ ONLY')
cr.execute("SELECT current_setting('cluster_name'), current_setting('mercado.deployment')")
assert cr.fetchone() == ('mercado-cvm-gz', 'production')
model = env['meli.optimization.case']
def load_screen():
    data = model.workbench_overview('', 0, 80)
    assert 80 in data['screening_batch_ids']
    return model.workbench_screening_results(80)
def measure(label, call, rounds=2):
    times, counts, probes = [], [], []
    for i in range(rounds + 1):
        cr.rollback()
        cr.execute('SET TRANSACTION READ ONLY')
        env.invalidate_all(flush=False)
        t = time.perf_counter()
        cr.execute('SELECT 1')
        cr.fetchone()
        probe = (time.perf_counter()-t)*1000
        n = cr.sql_log_count
        t = time.perf_counter()
        result = call()
        elapsed = time.perf_counter()-t
        cost = cr.sql_log_count-n
        if label == 'batch115':
            assert [row['id'] for row in result['rows']] == [355,354,353,352]
        if i:
            times.append(elapsed)
            counts.append(cost)
            probes.append(probe)
    print(label, 'p50/p95/max_s', statistics.median(times),
          sorted(times)[math.ceil(.95*rounds)-1] if rounds >= 30 else 'N/A', max(times),
          'SQL_min_max', min(counts), max(counts),
          'probe_median_ms', statistics.median(probes), flush=True)
try:
    measure('overview', lambda: model.workbench_overview())
    measure('batch115', lambda: model.workbench_overview('',0,115))
    measure('screen80', lambda: model.workbench_screening_results(80))
    measure('screen80_combined', load_screen)
finally:
    cr.rollback()
PY
```

- [x] 以上 #115 断言针对 12 月 15 日快照，数据变化先查明。#80 的概览可以为零，筛选行来自独立接口。组合场景对两条 RPC 的 SQL 分别设限，另报合计，脚本只近似串行后端用时。
- [ ] 浏览器 Network 单独核对两条请求及实际显示耗时。每次异常记为失败并中止排查。30 轮优先在隔离环境执行，生产低峰只抽测，不能把抽测说成 P95。
- **后续排查** 若 SQL 仍超标，按方法统计重复查询，先排查店铺回退、隐式字段预取和重复快照查找。若 SQL 达标但时间仍高，用实测往返和 SQL 总耗时判断剩余瓶颈。下一轮再评估减少串行 RPC 或改善链路，本轮不扩大范围。

### 发布和回退

- [x] 记录部署前运行分支提交号，确认两个工作树没有无关变更，功能和权限回归通过。确认没有正在执行的长任务，选择维护窗口。以下发布命令仅在获准实施且验收通过后执行。仅快进已审查提交，重启 Mac Odoo Web 服务加载 Python。无需迁移数据库或重启 PostgreSQL。

```bash
set -e
cd /Users/hugo_1/.codex/worktrees/single-product-effects/odoo
L=/Users/hugo_1/Workspace/PythonProject/odoo
old=$(git -C "$L" rev-parse HEAD)
new=$(git rev-parse HEAD)
printf 'before=%s after=%s\n' "$old" "$new"
test "$(git -C "$L" branch --show-current)" = 19.0
test -z "$(git -C "$L" status --porcelain)"
test -z "$(git status --porcelain)"
git merge-base --is-ancestor "$old" "$new"
git log --oneline "$old..$new"
```

- [x] 核对上面输出只包含本次修改。在同一终端、开发工作树根目录执行以下步骤。健康检查不通过即停止后续验证并查日志。若 launchd 服务不支持正常停止后自动拉起，先确认实际启动方式，避免强杀处理中请求。

```bash
git -C "$L" merge --ff-only "$new"
launchctl kill SIGTERM "gui/$(id -u)/local.odoo.mercado"
```

- [x] 用 `launchctl list | grep local.odoo.mercado` 核对新 PID，确认 `curl -fsS --max-time 10 http://127.0.0.1:8069/web/health` 成功。
- [ ] 在已登录的生产浏览器中打开首页、#115、#80、下一页和商品详情，核对列表总数、颜色、库存、图片及链接。确认没有异常或权限泄漏。
- **回退预案（本次未触发）**　若出现数据差异、越权或明显性能回退，停止发布。开发分支按逆序用 `git revert --no-commit` 依次撤回 `2f7337fd3 13e442115 397c1ce69 9c9b622ad f21e93f00`，检查差异后提交回退，再快进运行分支并按上述方式重载。保留方案和无关改动，禁止恢复旧数据库。复查同一组用例并登记结果。

# 店铺换图巡检操作手册

仅用于获得授权的 MLM 跨境 Full 店铺，覆盖传统刊登和无变体普通刊登。遇到本土只读账号、User Product、跨站或多刊登影响、SKU 关系不明时先核对。公司图库可跨店共享同公司的服装图，审批及发布权限仍按目标店检查。保留现有手工流程，遇到巡检占用时先到原记录处理。

## 先确认运行边界

管理员在 Odoo 系统参数中使用下列开关。值为 `1` 时开启，缺省或 `0` 时关闭。两项均跨店生效，变更前检查所有店的队列。

| 参数 | 关闭后的行为 |
| --- | --- |
| `meli_optimization.patrol_enabled` | 停止新定时批次、立即执行和新的巡检生成。仍可预览，已派发的生成任务可返回结果，已批准的发布不受此开关控制 |
| `meli_optimization.patrol_publish_enabled` | 停止新的巡检平台写入。允许保存审批和核对已发送请求，重新打开后积压的有效审批可继续发布 |

单条策略暂停仅停新调度。关闭浏览器不停止后台任务。开关不撤回已派发请求，也不代管原手工发布。紧急停写先关闭发布开关，再关闭调度开关，通知操作人员暂停手工写入。保留可读的工作台和发布角色，用于核对在途请求。

## 升级与回填

1. 另行取得部署指令，记录当前代码版本、插件版本、开关、策略、服务和在途请求。按变更窗口备份数据库、附件、对象存储映射及版本、受保护的服务配置和启动文件。在隔离环境验证可恢复性。先停新写入与调度，核对未完成动作，等待后台任务到达已提交的断点再停旧进程。
2. 同批升级 Odoo 插件 `meli_optimization` 和整个 `optimization_worker`，包括处理 `product.facts`、`image.generate` 的进程。两端必须一致地识别和校验 `patrol_images` 中的公司、来源记录及图片摘要。按现有发布流程执行模块升级并重启对应进程。确认两项参数关闭、访问规则及每分钟动作 `meli_optimization.cron_patrol_due` 已加载。
3. 分公司核对历史手工计划、审批凭证、发布单、爆款图库和服装版本的数量及内容。首次升级绑定表应为空。抽查无需显式绑定的唯一同源同色记录，歧义项交运营确认。检查店铺读取、优化编辑、图库使用、平台写入权限及 COS、图片和分类服务健康状态。
4. 在已确认数据库和公司范围的维护会话中，以当前公司为单位执行下列 Odoo shell 代码。每页提交，记录无法判定归属的计划 ID。中断后从零重扫安全。对照 `garment_swap` 计划总数与有计划引用的使用记录数，第二遍新增应为零。查明异常涉及的商品再放行，保留历史记录。

```python
ui = env['meli.optimization.case']
usage = env['meli.optimization.patrol.usage']
scope = [('company_id', '=', env.company.id), ('plan_id', '!=', False)]
for sweep in range(2):
    before = usage.search_count(scope)
    cursor = 0
    while True:
        page = ui._patrol_backfill(cursor, limit=200)
        env.cr.commit()
        print(env.company.id, page['cursor'], page['unresolved'])
        if page['done']:
            break
        cursor = page['cursor']
    print('新增', usage.search_count(scope) - before)
```

## macOS 角色启停

以下命令仅用于批准后的运行环境，在仓库根目录执行。部署账号应独占可写的 `.local` 目录，具备读取 `.local/odoo.conf` 和运行 `.venv/bin/python` 的权限。核对配置与现有 `optimization_worker/db_target.py` 白名单一致。启动探测及每笔事务都校验数据库身份、服务器角色及部署状态。遇到目标不符时停进程核查配置、隧道和 PostgreSQL 环境覆盖，禁止放宽校验。

先生成配置并检查内容。生成函数仅返回字节，不加载服务。

```sh
PYTHONPATH=deploy/mercado .venv/bin/python - <<'PY'
from pathlib import Path
from optimization_worker.patrol_launchd import build_plist
for role in ('scan', 'publish'):
    path = Path('.local') / f'local.odoo.mercado-patrol-{role}.plist'
    path.write_bytes(build_plist(Path.cwd(), role))
PY
plutil -lint .local/local.odoo.mercado-patrol-*.plist
```

`scan` 每分钟补查到期策略，处理预览、扫描、准备、分配、生成和结果收集。Odoo 定时动作也能创建到期批次，同一策略每日去重。仅停扫描进程仍可能积压新批次。`publish` 推进审批后的发布和核对。只读试点先保留两个开关关闭。启动时一次选一个角色，核对状态后再启动另一个。

```sh
role=scan
domain="gui/$(id -u)"
label="local.odoo.mercado-patrol-$role"
mkdir -p "$HOME/Library/LaunchAgents"
install -m 600 ".local/$label.plist" "$HOME/Library/LaunchAgents/$label.plist"
launchctl bootstrap "$domain" "$HOME/Library/LaunchAgents/$label.plist"
launchctl print "$domain/$label"
```

发布角色改用 `role=publish` 并重新设置 `label`。停单个角色时核对所选标签，再执行 `launchctl bootout "$domain/$label"`。长期停用将对应 plist 移出 LaunchAgents 并保留备份。启用 KeepAlive 后仅杀进程会自动重启。检查 `.local/patrol-{scan,publish}.log` 及对应的 `-errors.log`，限制访问并轮转。每角色使用独立的同名 `.lock`，`--role all` 同时占用两把锁。遇到锁冲突检查重复实例，禁止删除运行中的锁文件。调试用 `--once` 会实际执行一个检查点。

## 试点核对清单

- [ ] 先对 1584 做只读预览。核对卖家、站点、物流及影响范围。默认北京时间 02:00，逐图片变体合并尺码，库存严格大于 15，近 168 小时创建且仍为 paid 的商品订单少于 3，距上次核验成功超过 14 天或从未换图。抽查同款双色共享订单、零库存断码和未知量阻断。
- [ ] 核对完整扫描、命中和排除原因、参考来源及版本、构图组和预计张数。商品搜索超出已验证的 1,000 条范围、订单无法再拆窗、分页缺失或两遍读取漂移时不得放行部分结果。
- [ ] 只在明确批准的范围内启用生成。按店和策略复核实际命中范围。若策略无法收窄到授权范围，停留在预览。每轮无每日配额。抽查分类和质检、同色依据、原图摘要、永久去重和同组图序。
- [ ] 检查全局已批准及发布中积压。先保持发布关闭，仅人工批准试点的一组，确认店铺、受影响的全部尺码、主图、排序和删图，部分成功需明确确认。取得写入授权后再启用发布。检查发布单回读、根图库及每个 SKU，其他变体图序和非图片字段应保持不变。
- [ ] 仅在发布已核验且次日按间隔排除后扩大范围。二轮参考应来自可信原图或当前公司图库。已知生成结果不得用作服装原图。

## 每日监控与异常恢复

按公司、店铺、策略、业务日期记录批次 ID、明细 ID、任务与发布单 ID，避免复制令牌、买家信息和图片字节。

| 检查项 | 核对方式与处理 |
| --- | --- |
| 扫描完整性 | 巡检任务 → 历史，分开统计应执行、已创建、合并、完整和不完整。完整率按已结束扫描中 complete 的占比，另报排队和扫描中数量。检查诊断、两遍商品清单及订单窗口 |
| 积压与失败 | 按状态统计数量、最老等待时长、失败原因和重试时间。关注待分类、待补库、生成中、质检失败、待审批、批准未发、发布中及结果待核对。检查服务和存储，按原单续跑 |
| 图库覆盖与分布 | 记录命中、可生成及参考来源分布。按公司、批次、类别和 `group_key` 汇总使用表的 reserved、used、released，另查 unresolved 及长期预占。区分本轮与近 30 天的使用次数 |
| 发布核验 | 对照已批准清单、发布进度、核验时间和效果记录。成功只计 published，批准和上传不计成功。检查未批准目标写入数为零，异常立即关写 |

1. Worker 中断后恢复原角色。领取租约为 300 秒，每 60 秒续租，等待过期回收。保留原任务、请求键、计划和已提交步骤。读取失败按重试时间检查，扫描不完整时先修复证据再重新巡检。
2. 在「换图审批」查看结果待核对、发布中或已批准待发布。填写原因与平台证据，先做只读核对。已发送的步骤有 180 秒在途保护，超时也不能据此断定写入失败。核对父商品和站点成员、目标图片以及所有同款 SKU 的图序。结果不明、部分生效或证据不全时保持母商品互斥，禁止盲目重发。
3. 原发布人失权时，仅同公司且具备目标店访问、优化编辑、平台写权限的系统管理员能接管核对，原发布人不变。管理员不得代发。部分生效的记录保持冻结，人工处理后再次核对。可靠证明未派发或已无在途且平台完整图序与原始一致，才可关闭旧凭证并退回重新审批。
4. 未取得图片 ID 的未知上传需人工检查。只有原发布人能在确认未绑定后放弃该上传。权限无法恢复时保留互斥。记录处理人、原审批、原因、读回结果及后续审批，禁止直接改状态或清空历史。

## 回退与隔离复验

先关写入，再停新调度，暂停策略并清点在途生成和发布。保留能够只读核对的当前版本直至未决动作完成或已安全隔离。备份最新使用历史和审计，确认数据库兼容性后按恢复方案同步回退插件与 Worker，核对服务配置和关闭状态。代码回退不会恢复平台图片，恢复旧图需重新核验、另行审批并读回全部 SKU。禁止用旧库覆盖尚未核对的最新回执。

以下开发验证仅创建临时 PostgreSQL 集群，使用模拟凭据和本地图片。两条命令串行运行。升级命令只接受可信的旧版 Git 引用，先安装归档插件并保存旧数据，再由新进程在同一临时库升级和核对。

```sh
.venv/bin/python deploy/mercado/tests/run_optimization_odoo.py --http --browser
.venv/bin/python deploy/mercado/tests/run_optimization_odoo.py --patrol-upgrade 8f4a1e815
```

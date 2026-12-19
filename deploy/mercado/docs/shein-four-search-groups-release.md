# SHEIN 四组搜索词 V5 正式部署与回滚手册

本手册对应[实施计划第五阶段](../../../docs/superpowers/plans/2026-12-19-shein-four-search-groups.md)。当前是待实施方案。下列命令用于功能完成并通过测试后的发布窗口。不要整篇连续执行，逐段检查退出码和验收条件，任一项失败即停在当前步骤，按第七节恢复。所有命令在同一个本机 Bash 会话执行。只记录脱敏结果，凭据、完整 plist、任务原文、数据库和本地账本均不得提交 Git。

## 一、发布对象和开关

| 对象 | 当前配置和发布范围 |
|---|---|
| 正式代码 | `/Users/hugo_1/Workspace/PythonProject/odoo` 的 `19.0`。它同时是运行目录，更新工作树即会改变运行文件 |
| Odoo | `local.odoo.mercado`，原有启动包装脚本转入 `optimization_worker.odoo_launchd`。保留包装脚本、环境和原 plist。HTTP 在本机 8069 |
| 正式数据库 | `.local/odoo.conf` 通过本机 15432 隧道连接云端 PostgreSQL 16 的 mercado。实际目标必须通过 db_target.CLOUD 校验。不得使用旧的本机 5433 库 |
| 业务模块 | `meli_optimization`，Python 模型、返回字段校验和 OWL 资源一起交付。预计无需迁移历史数据。发布前按最终差异核实 |
| 研究 Worker | `local.odoo.optimization-research-host`，保留 scoped 身份。研究服务负责生成、封存、执行、恢复。仅修改该服务的 V5 开关 |
| 其他服务 | 事实、关键词、图片、链接采集等服务按实际导入的修改文件决定是否需要重载。先排空共用 Odoo 的在途操作。数据库隧道、COS、代理和无关服务保持原样 |
| 浏览器 | 维持现有单查询指令。若最终未改扩展且能力检查通过，则无需重载。若修改扩展，先在隔离环境验证版本和兼容性，记录旧包，切换后核对实际加载版本、排序和回传 |
| 新增开关 | `SHEIN_FOUR_GROUP_SNAPSHOTS` 正式配置 all。服务端为新快照写入 search_group_schema=5，只有满足范围且携带该标记的快照才使用 V5。旧快照不回填。off、缺失或非法配置关闭新生成，已封存任务保持原样 |
| 继承开关 | 保留 SHEIN_DRESS_V4_SNAPSHOTS、SHEIN_RANKED_SNAPSHOTS、SHEIN_RANKED_BATCH、SHEIN_RANKED_SORTS。编写时磁盘配置为评分快照 489,490，批量 1，单排序。发布当日以实际生效配置为准 |

**一次发布，新快照直接启用。** 完成隔离验证后，在同一维护窗口升级 Odoo、配置研究服务为 all 并启动。无需先运行旧策略对照任务、配置快照名单或等待盲评。停机时长以隔离库升级预演和服务启动实测为准。发布执行人核对版本、服务配置和进程，测试执行人验证首个 V5 任务，运营人员后续观察业务效果。

## 二、发布前准备，不改变运行目录

- [ ] **D1　锁定发布提交。** 五阶段代码和文档已提交，工作树干净，完整自动回归与隔离库升级已通过。隔离库须在已有旧版模块上执行一次升级，不能只测全新安装。若当前实现分支已更名，先核对再替换变量。运行目录与候选分支均须纳入检查。

```bash
umask 077
set -o pipefail
export R=/Users/hugo_1/Workspace/PythonProject/odoo
export DEV=/Users/hugo_1/.codex/worktrees/single-product-effects/odoo
export L="$HOME/Library/LaunchAgents" DOMAIN="gui/$(id -u)"
export WEB=local.odoo.mercado RESEARCH=local.odoo.optimization-research-host
export PRIVATE="$R/.local/optimization-codex-worker"
export P="$R/.venv/bin/python" PYTHONPATH="$R/deploy/mercado" PYTHONDONTWRITEBYTECODE=1
export OUT="$R/.local/optimization-backups/shein-v5-$(date +%Y%m%d-%H%M%S)"
cd "$R" && test "$(git branch --show-current)" = 19.0
test "$(git -C "$DEV" branch --show-current)" = codex/shein-keyword-research
test -z "$(git status --porcelain)" && test -z "$(git -C "$DEV" status --porcelain)"
git fetch origin 19.0
export OLD="$(git rev-parse HEAD)" NEW="$(git -C "$DEV" rev-parse HEAD)"
test "$NEW" != "$OLD" && git merge-base --is-ancestor "$OLD" "$NEW"
git merge-base --is-ancestor origin/19.0 "$NEW"
git log --oneline origin/19.0.."$NEW"
git diff --stat "$OLD" "$NEW"
git diff --check "$OLD" "$NEW"
git show "$NEW:deploy/mercado/optimization_worker/shein_four_groups.py" >/dev/null
mkdir -m 700 "$OUT"
printf '%s\n' "$OLD" "$NEW" "$(git rev-parse origin/19.0)" > "$OUT/revisions"
```

编写时本地 19.0 相对本地缓存的 origin/19.0 领先 17 个提交。用 fetch 后的日志核对本次推送的全部内容。若无法快进或有未评审差异，先在独立集成工作树合并、解决冲突、重跑测试，并用验收通过的提交重新完成 D1。禁止在正式目录处理冲突、强推或通过清空工作树发布。远端有自动部署时先核实触发关系，避免双重发布。

- [ ] **D2　核对服务和数据库身份。** 以下仅查看允许展示的字段。确认两个服务均由当前用户的 launchd 管理且进程稳定，磁盘与生效配置一致。若线上由其他管理器接管，停止本手册中的服务切换。

```bash
for label in "$WEB" "$RESEARCH"; do
  plutil -lint "$L/$label.plist"
  launchctl print "$DOMAIN/$label" | grep -E 'state =|pid =|working directory =|SHEIN_|OPTIMIZATION_RESEARCH_SCOPED'
  cp -p "$L/$label.plist" "$OUT/$label.plist"
done
"$P" - <<'PY'
import os, plistlib
from pathlib import Path
for name in ("WEB", "RESEARCH"):
    label = os.environ[name]
    doc = plistlib.loads((Path(os.environ["L"])/(label+".plist")).read_bytes())
    assert doc["Label"] == label and doc["WorkingDirectory"] == os.environ["R"]
    if name == "RESEARCH":
        env = doc["EnvironmentVariables"]
        assert env.get("OPTIMIZATION_RESEARCH_SCOPED") == "1"
        assert env.get("SHEIN_FOUR_GROUP_SNAPSHOTS", "off") == "off"
        print({k:v for k,v in env.items() if k.startswith("SHEIN_")})
PY
curl -fsS --max-time 5 http://127.0.0.1:8069/web/health
df -h "$R"
```

建立下列只读检查函数。它验证隧道实际连接的集群，检查模块安装状态、运行任务和研究账本。输出只有任务编号、类型、状态、时间和数量。running 中包括已过期租约，必须先对账。查询通过后再检查工作台中待核实回执、浏览器操作和待提交图库，避免在外部请求中途重启。

```bash
check_shein_release_idle() {
  "$P" - <<'PY'
import configparser, os, sqlite3
from contextlib import closing
from pathlib import Path
from optimization_worker import db_target
cfg = configparser.ConfigParser(interpolation=None)
cfg.read(Path(os.environ["R"])/".local/odoo.conf")
options = cfg["options"]
assert db_target.expected_identity(options) == db_target.CLOUD
with closing(db_target.connect_checked(options)) as connection, connection.cursor() as cur:
    cur.execute("SELECT state, latest_version FROM ir_module_module WHERE name='meli_optimization'")
    module = cur.fetchone()
    print("module", module)
    assert module and module[0] == "installed"
    cur.execute("SELECT id,task_type,state,lease_expires_at FROM meli_optimization_task WHERE state='running' ORDER BY id")
    running = cur.fetchall()
    print("running", running)
path = Path(os.environ["PRIVATE"])/"research-scoped-worker.sqlite"
with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as db:
    active = db.execute("SELECT count(*) FROM runs WHERE json_extract(record,'$.done') IS NOT 1").fetchone()[0]
    print("unfinished journal entries", active)
if running or active:
    raise SystemExit("Reconcile or drain before release")
PY
}
check_shein_release_idle
```

- [ ] **D3　核对回退所需的服务配置。** 本次部署不备份正式 PostgreSQL 数据库或本地 SQLite 账本，也不要求提供已有数据库备份。只核验 D2 留存的两个启动配置文件，供配置回退使用。代码和配置回退无法撤销已经提交的数据变更。

```bash
shasum -a 256 "$OUT/$WEB.plist" "$OUT/$RESEARCH.plist" > "$OUT/SHA256SUMS" &&
  shasum -a 256 -c "$OUT/SHA256SUMS"
```

## 三、维护窗口与兼容代码上线

- [ ] **D4　排空和停服。** 暂停新的独立采集提交，暂停会自动领取新任务的入口，等在途任务、回执和写入完成。记录原本加载的相关服务清单，只恢复原先加载的服务。若有可领取任务且无法阻止竞争领取，改到队列排空的窗口。先停研究服务，再复查任务，最后停 Web。每次 bootout 后确认旧 PID 已退出，不对仍有写入的进程强制终止。

```bash
check_shein_release_idle && launchctl bootout "$DOMAIN/$RESEARCH"
check_shein_release_idle && launchctl bootout "$DOMAIN/$WEB"
lsof -nP -iTCP:8069 -sTCP:LISTEN
```

最后一条预期无监听，lsof 此时返回 1。服务尚未完全退出时等待并复查。任一步失败时按第七节恢复原服务。

- [ ] **D5　切换本地 19.0，升级一次业务模块。** 只快进至已测试的 NEW。升级前重验目标数据库。用正式配置、禁 HTTP 和 cron、仅更新 meli_optimization。若最终改动引入新依赖、破坏性迁移或需要额外模块，先修订手册和回退预演。

```bash
test "$(git rev-parse HEAD)" = "$OLD" && test -z "$(git status --porcelain)" && git merge --ff-only "$NEW"
test "$(git rev-parse HEAD)" = "$NEW" && check_shein_release_idle &&
  "$P" odoo-bin -c "$R/.local/odoo.conf" -d mercado -u meli_optimization \
    --stop-after-init --no-http --max-cron-threads=0 --logfile="$OUT/upgrade.log"
tail -n 40 "$OUT/upgrade.log"
```

以升级进程退出码 0、模块加载完成、无未处理异常、数据库模块状态 installed 为通过标准。tail 成功不能证明升级成功。不在失败后连续重跑升级。

- [ ] **D6　先恢复 Odoo，暂不开放新采集入口。** 用 D2 核实过的原 plist 拉起，禁止用覆盖安装替换现有 Web 包装脚本。

```bash
check_shein_release_idle && launchctl bootstrap "$DOMAIN" "$L/$WEB.plist"
curl -fsS --retry 12 --retry-connrefused --retry-delay 3 --max-time 5 http://127.0.0.1:8069/web/health
"$P" -m optimization_worker.db_target
launchctl print "$DOMAIN/$WEB" | grep -E 'state =|pid =|working directory ='
```

确认 health 返回 pass，重新打开运营工作台，验证登录、历史任务只读展示、创建表单和新资产加载。若扩展有变化，在此时验证。旧版兼容性用已有数据检查，不新建旧策略任务。

## 四、直接为新快照启用 V5

- [ ] **D7　配置研究服务。** 确认该服务仍处于 D4 停止状态。阶段二须同步修改 research_launchd.py 的 plist_bytes 和 service_environment，测试 scoped 模式透传、非 scoped 隔离、缺省与非法值关闭。增加只打印开关及规则修订号的启动日志。禁止打印完整环境。只在终端 export 无法保证生效，禁止使用默认 --install 覆盖现有配置。

下列函数仅编辑研究服务 plist 中一个指定键，每次修改前留存原 plist。每次使用前确认研究队列已排空、没有在途回执，检查启动文件未被他人同时修改。默认使用完整的空闲检查。若仅切换研究服务时其他业务仍在运行，可在核对任务类型和服务归属后单独安排研究服务的空闲窗口。任何一步报错立即停止，按第七节恢复。

```bash
write_shein_v5_scope() {
  local scope="$1" plist="$L/$RESEARCH.plist" before
  check_shein_release_idle || return 1
  before="$(mktemp "$OUT/research-before.XXXXXX")" || return 1
  cp -p "$plist" "$before" || return 1
  printf 'Saved prior plist at %s\n' "$before"
  "$P" - "$scope" "$plist" "$before" <<'PY' || return 1
import os, pathlib, plistlib, stat, sys, tempfile
scope, target, prior = sys.argv[1:]
if scope not in ("off", "all"):
    raise SystemExit("Invalid scope")
path = pathlib.Path(target)
info = path.lstat()
assert stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
assert stat.S_IMODE(info.st_mode) == 0o600
old = pathlib.Path(prior).read_bytes()
doc = plistlib.loads(old)
assert doc["Label"] == os.environ["RESEARCH"] and doc["WorkingDirectory"] == os.environ["R"]
env = doc["EnvironmentVariables"]
assert env["OPTIMIZATION_RESEARCH_SCOPED"] == "1"
env["SHEIN_FOUR_GROUP_SNAPSHOTS"] = scope
with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
    tmp.write(plistlib.dumps(doc))
    tmp.flush()
    os.fsync(tmp.fileno())
assert plistlib.loads(pathlib.Path(tmp.name).read_bytes()) == doc and path.read_bytes() == old
os.replace(tmp.name, path)
PY
  plutil -lint "$plist" || return 1
}
```

- [ ] **D8　首次启动即设为 all。** 只有新快照的服务端标记和现有 SHEIN US 独立采集首页条件同时满足才使用 V5。旧快照即使排队尚未封存，也走原版本。已封存任务的版本优先。保持原有视觉评分资格、排序和批量参数。

```bash
write_shein_v5_scope all && launchctl bootstrap "$DOMAIN" "$L/$RESEARCH.plist"
launchctl print "$DOMAIN/$RESEARCH" | grep -E 'state =|pid =|working directory =|SHEIN_|OPTIMIZATION_RESEARCH_SCOPED'
tail -n 80 "$PRIVATE/research-service.stderr.log" | grep -E 'SHEIN_FOUR_GROUP_SNAPSHOTS|Research readiness|failed|Traceback'
```

核对新 PID、scoped=1、SHEIN_FOUR_GROUP_SNAPSHOTS=all 和进程内日志，检查 Chrome、视觉判断、回传能力。日志无匹配行不能作为成功依据。若值丢失或启动失败，先核对环境透传，保持新入口暂停并修复，必要时执行 R2。就绪后恢复原先加载且需要恢复的服务和采集入口。

## 五、首单验收和远端同步

- [ ] **D9　首个正式任务直接测试 V5。** 使用有明确人群、风格和设计特征的源图创建一条新的合格快照，记录公司、快照号、任务号和 K，点一次“一键开始采集”。检查快照顶层 search_group_schema=5、封存 search_term_version=5。核对实际词序、扩展“类别＋人群＋主风格”、兜底“类别＋人群”。信息完整时应封存四组，允许提前停止，未执行的组须有原因。沿事实、关键词、搜索、去重、视觉、图库回执和工作台逐项确认。单排序最多 4 页，已启用三排序时最多 12 页。新任务未进入原有评分名单时按普通采集验收，不附带开启评分。仅有心跳或排队状态不算通过。

- [ ] **D10　同步远端。** 远端发布在本次授权范围内、完整差异已核对并且不存在额外未协调的自动部署时执行。检查正常推送结果，拒绝非快进时暂停后续远端操作并重新集成。仅本地部署时将远端状态单列为未同步。

```bash
test "$(git rev-parse 19.0)" = "$NEW" && git push origin refs/heads/19.0:refs/heads/19.0
test "$(git ls-remote origin refs/heads/19.0 | cut -f1)" = "$NEW"
```

## 六、发布后观察

- [ ] **D11　建议在切换后 5 分钟、30 分钟及下一业务日检查。** 首次检查 Odoo 可用性、OWL 资源、研究服务进程和能力。第二次核实首批实际执行词、超时、重试、回执、入库与早停。下一业务日统计有效结果和耗时。如有可比历史样本，可按实施计划 5.5～5.6 复查质量变化。无历史样本只记录 V5 实测值。检查没有连续新租约过期、重复领取同一页、无解释的零词或第四组错位。没有新业务时明确记录样本不足。
- [ ] **D12　记录发布证据。** 每个 V5 样本保留以下字段，记录版号、运行路径、远端同步状态、配置校验结果、升级日志位置及监控结论。关键信息以任务记录和实际回执为准。

| 版本与快照 | 任务 ID | 排序与批量 | 封存组／实采组 | 首页数 | 去重新增 | 视觉通过 | 入库／K | 有效秒数 | 停止原因与异常 |
|---|---|---|---|---|---|---|---|---|---|
| V5 新快照 | 待实测 | 按实际配置 | 待实测 | — | — | — | — | — | — |

## 七、分级回滚

| 触发条件 | 立即处置 | 恢复判据 |
|---|---|---|
| 质量或耗时未达标 | 核实影响，必要时在空闲窗口关闭 V5 生成 | 新快照走旧策略，已封存 V5 摘要保持不变 |
| 错归属、重复入库、跨公司、错误重放 | 立即暂停受影响采集入口，停止派发，保留在途记录并核实外部回执。若服务继续造成错误写入，优先隔离受影响的研究服务 | 停止新增异常，逐项对账，修复通过隔离回放后再恢复 |
| 研究服务 plist 无法加载 | 恢复本次切换前的 plist，核对原开关与身份 | 服务稳定运行，能力恢复，旧任务能读取 |
| 升级失败且尚无 V5 数据 | 停止启动后续服务，核对模块状态和升级事务。满足兼容条件才回退代码 | 原模块和旧任务可读、前端加载正常、无重复写入 |
| 已产生 V5 封存、回执或新业务写入 | 保留兼容读取代码，先关生成，再发布向前修复 | 原 V5 任务能按原摘要续跑，旧策略回退可用 |
| 已证实数据损坏 | 停止相关写入，用任务编号和回执核对影响范围，单独评审数据修复方案 | 库、文件、任务和外部回执一致，完成丢失写入核对 |

- [ ] **R1　业务回退。** 先暂停新增，再在空闲时执行。开关只作用于未封存任务。已启动的任务不会被撤销，不能通过重复创建任务补救。

```bash
check_shein_release_idle && launchctl bootout "$DOMAIN/$RESEARCH"
write_shein_v5_scope off && launchctl bootstrap "$DOMAIN" "$L/$RESEARCH.plist"
launchctl print "$DOMAIN/$RESEARCH" | grep -E 'state =|pid =|SHEIN_FOUR_GROUP_SNAPSHOTS'
```

- [ ] **R2　恢复研究服务配置。** 当研究服务已停止且切换失败时，选择最近一次确认可用的研究服务 plist 副本。下例使用 D2 原始关闭配置，先比对确认没有需要保留的并发变更。若服务尚在运行，先在安全边界停掉该服务。保留启动包装脚本与 scoped 身份。若 Web 在维护窗口中被停用且代码和数据库已确认可用，先按 D6 恢复 Web。

```bash
shasum -a 256 -c "$OUT/SHA256SUMS" &&
  plutil -lint "$OUT/$RESEARCH.plist" &&
  cp -p "$OUT/$RESEARCH.plist" "$L/$RESEARCH.plist" &&
  launchctl bootstrap "$DOMAIN" "$L/$RESEARCH.plist"
```

若在 D4 停服后、D5 切换前中止且配置未变，直接按 D6 用原文件启动已停服务，无需执行 R2。仅在确认服务未加载时执行 bootstrap。

- [ ] **R3　代码回退。** 仅限没有 V5 数据、旧代码仍兼容当前数据库和前端，且差异全部属于本次发布。停服后从 NEW 建立修复分支，以 OLD 与 NEW 的受审差异生成逆向提交。先在隔离工作树验证，按 D1～D6 正常快进发布，再用原关闭配置恢复研究服务，跳过 D7～D9，按 D10 核对远端。若包含其他提交，仅逐个还原本次变更。禁止对正式目录强制重置、覆盖账本或恢复旧库。无法确认数据库兼容时维持维护窗口并优先修复新版本。

```bash
git diff --stat "$OLD" "$NEW"
git diff --binary "$OLD" "$NEW" > "$OUT/release.patch"
git worktree add -b "codex/shein-v5-recovery-$(date +%Y%m%d%H%M%S)" "$OUT/recovery" "$NEW"
git -C "$OUT/recovery" apply --reverse --check "$OUT/release.patch"
git -C "$OUT/recovery" apply --reverse --index "$OUT/release.patch"
git -C "$OUT/recovery" diff --cached --check
git -C "$OUT/recovery" diff --cached --exit-code "$OLD" --
```

上例最后一条应无差异，表示暂存树与 OLD 一致。另行核对并在隔离目录提交、测试，使用该修复分支和实际 worktree 替换 D1 的候选分支与目录。回退版本不要求存在 V5 文件。已推送版本使用新的回退提交同步，禁止强推。保留部署后的增量写入。

- [ ] **R4　回滚闭环。** 复测 health、正式数据库身份、模块 installed、旧任务读取与新任务策略。已封存 V5 需验证原摘要、原执行位置、已确认回执和图库计数。记录影响范围、发布与恢复时间、已处理任务、待核实项和最后可用版本。

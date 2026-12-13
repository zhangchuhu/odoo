# Mercado PostgreSQL 16 迁移实施计划

> 本文记录切换前的情况。生产库已于 2026-12-13 迁至腾讯云，当前状态见[正式切换记录](2026-12-13-mercado-cvm-cutover.md)。

> 后续实施使用 executing-plans 技能逐项执行并保留检查记录。已完成现场勘察，Mac 隔离演练的结果见设计文档，尚未切换生产。

**目标**　把 Mac 的 mercado 迁到广州 CVM，保证唯一写入端、附件可读、队列可恢复、有回切路径。

**架构**　Mac 保留应用和工作进程，经独立 SSH 本地转发连接云端 PostgreSQL。先在隔离环境演练，正式窗口停写、全量逻辑迁移、核验后逐项恢复。

**技术栈**　Odoo 19、PostgreSQL 16、OpenSSH、launchd、Ubuntu 24.04、COS。

**设计依据**　[容量、架构、性能与备份设计](../specs/2026-12-13-mercado-cvm-postgresql.md) · [只读验收 SQL](2026-12-13-mercado-manifest.sql)

## 全局约束

- 实际运行目录为 Mac 上的 `/Users/hugo_1/Workspace/PythonProject/odoo`。本方案在独立工作树内，执行前对比两个目录，保留双方未提交改动。严禁直接覆盖整个仓库或 .local。
- 每个阶段记录日期、执行人、源与目标标识、耗时、结果和失败原因。命令示例按所在主机分段在独立 Bash 会话执行，Mac 默认 zsh 请先进入 /bin/bash，前置条件不通过就停。所有凭据走权限 0600 的独立配置或交互式输入，禁止打印连接串、令牌、业务明细。
- 目标只迁 `mercado`。保留原库数据、原 Web 隧道、COS 原图、Odoo filestore 和现有业务状态。禁止两端同时接收业务写入，演练期间只允许源库承担生产业务，演练库不得对外发布、扣费或刷新真实令牌。
- 性能、容量、备份和回切测试任一失败，维持原配置运行。正式窗口需确定停写时间，由生产负责人通知使用者。以下命令未对生产执行。

## 重点检查

1. 隧道断线或目标错误时，全部写入端必须拒绝写入，不能拉起旧库。
2. 研究扫描的数千次往返可能超过 15 秒，核对超时、心跳和同一任务重复执行。
3. 区分过期租约与实际外部请求，防止重发图片或标题、重复计费。
4. 同库名演练不得共用生产的暂存、会话、COS 上传与通知通道。
5. 放开新写入以后，回切必须带回云上新数据及对应的文件状态。

## 本次预演与后续放行条件

[Mac 隔离恢复脚本](2026-12-13-mercado-rehearsal.py) 使用单一 PostgreSQL 导出快照，让源库清单和 pg_dump 看到相同版本的业务表。临时 PG16 实例只开放专属目录中的 Unix 套接字，使用独立角色恢复，不启动业务进程。运行需约 8 GiB 本机可用临时空间，macOS 运行目录已在脚本中明确限定。运行结束自动删除临时实例与导出包，不能将预演当作异机备份。

从此工作树根目录执行以下命令。

```bash
.venv/bin/python docs/superpowers/plans/2026-12-13-mercado-rehearsal.py
```

序列位置不受 MVCC 快照冻结，附件也可能被同时修改。在线遇到差异时记录并在停写后复核，禁止直接跳过。云端 PostgreSQL 16 的 Linux 排序规则、实际磁盘速度及跨网 Odoo 功能仍需再验证。正式迁移不要复用本机预演的临时套接字身份认证配置。

| 关口 | 通过条件 | 未通过时 |
|---|---|---|
| 云资源 | 已批准磁盘预算，目录挂载和备份仓库已验证 | 维持源库正常服务，先做本机优化 |
| 任务和数据 | 44 条过期租约逐笔分类，有真实外部结果的先对账。停写时重新采样，全量清单无差异 | 保留不确定任务，禁用对应自动重试和发布 |
| 性能 | 压测重试扫描、列表、心跳与断网恢复达到设计指标 | 延迟优化后重测 |
| 业务切换 | 已演练写后回切，确认窗口及恢复负责人，只有一个写入目标 | 不放开新写入 |

## 第 1 步　建立可回退的基线

**涉及文件**　`.local/odoo.conf`、`.local/data/filestore/mercado`、`.local/image-storage`、`.local/local.postgresql.mercado.plist`、`~/Library/LaunchAgents/local.odoo.*.plist`。

- [ ] 在 Mac 记录运行版本、已加载的 LaunchAgent、其他调度器和手工启动的写入进程。重点排查店铺令牌定时同步、MCP、独立 Odoo shell、自动发布、COS 与四类 Worker。记录每项原始状态，仅恢复先前启用项。
- [ ] 备份运行配置、启动脚本、代理配置和私有凭据引用。取数据库和文件的一致性备份，保存到已确认私有且加密的异机位置，演练恢复。不要把任何数据库备份写入商品图桶。
- [ ] 为下面的 Mac 命令建立环境。准备只含本地源和云端目标两条精确匹配记录的临时 pgpass，主机均为 127.0.0.1，使用不同口令，禁止通配符。先核实 5433 指向本地 16.15，15432 尚未被占用。

```bash
set -euo pipefail
umask 077
LIVE=/Users/hugo_1/Workspace/PythonProject/odoo
PLAN=/Users/hugo_1/.codex/worktrees/single-product-effects/odoo/docs/superpowers/plans
SQL="$PLAN/2026-12-13-mercado-manifest.sql"
PG=/opt/homebrew/opt/postgresql@16/bin
RUN=$(date +%Y%m%d-%H%M%S)
OUT="$LIVE/.local/cvm-migration/$RUN"
mkdir -p "$OUT"
export PGPASSFILE="$LIVE/.local/cvm-migration/pgpass"
test -s "$SQL"
test -s "$PGPASSFILE"
test "$(stat -f '%Lp' "$PGPASSFILE")" = 600
cd "$LIVE"
source_db() { "$PG/psql" -Xw -v ON_ERROR_STOP=1 -h 127.0.0.1 -p 5433 -U ubuntu -d mercado "$@"; }
target_db() { "$PG/psql" -Xw -v ON_ERROR_STOP=1 -h 127.0.0.1 -p 15432 -U mercado_app -d mercado "$@"; }
cloud_admin() { ssh -i "$HOME/.ssh/cvmgz.pem" -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o BatchMode=yes ubuntu@134.175.152.216 "$@"; }
ID_SQL="SELECT current_database(), current_user, inet_server_port(), current_setting('cluster_name'), pg_is_in_recovery()"
source_db -c "$ID_SQL"
source_db -qAt -f "$SQL" > "$OUT/baseline.txt"
cloud_admin 'df -h /; free -h; lsblk; command -v pg_lsclusters && pg_lsclusters || true'
```

预期源库返回 `mercado | ubuntu | 5433 | 空 | f`。正式集群标记另设 `mercado-cvm-gz`。初次清单只用于查错，最终比对需停写后重取。每轮新建 RUN 和 OUT，禁止复用历史 dump。

## 第 2 步　云端准备

**涉及文件**　`/etc/fstab`、`/etc/postgresql/16/mercado/{postgresql.conf,pg_hba.conf}`、`/etc/ssh/sshd_config.d/70-mercado-db.conf`。

- [ ] 确认容量预算。优先添加 50 GiB 加密数据盘，核对卷 ID、文件系统及现有数据后按 UUID 挂载至 /srv/mercado。不得格式化现有系统盘。配置 PostgreSQL 服务依赖挂载点，测试未挂载时拒绝启动，确保数据和传输文件不会落回根盘。
- [ ] 确认云安全组和主机防火墙没有开放数据库公网入站。保留现有 SSH 管理会话和 Web 隧道，核对 SSH 密钥及恢复通道。变更 SSH 配置前验证第二个管理会话可用。
- [ ] 在云端先安装 postgresql-common 及客户端，检查 `pg_lsclusters`。全新环境在安装服务端前将 `/etc/postgresql-common/createcluster.conf` 的 `create_main_cluster = false` 配好，避免自动创建占用 5432 的 main。创建前确认 5432 空闲，数据路径为空，下面命令只在新环境执行一次。若已有实例，停止并复核，不能删库腾端口。

```bash
sudo apt-get update
sudo apt-get install postgresql-common postgresql-client-16
# 配置并确认 create_main_cluster = false 后再继续
sudo apt-get install postgresql-16
pg_lsclusters
mountpoint -q /srv/mercado
df -h /srv/mercado
sudo install -d -m 0700 -o postgres -g postgres /srv/mercado/pg16
sudo install -d -m 0700 -o ubuntu -g ubuntu /srv/mercado/incoming
sudo pg_createcluster 16 mercado --port=5432 --locale=en_US.UTF-8 --encoding=UTF8 --datadir=/srv/mercado/pg16/data
```

- [ ] 设置 `listen_addresses='127.0.0.1'`、`cluster_name='mercado-cvm-gz'`、`password_encryption='scram-sha-256'` 和设计中的内存参数。pg_hba 保留本地 postgres 的 peer 管理，按顺序为应用设置下列规则，置于任何宽泛 host 规则之前。专用实例不保留宽泛 trust。隧道加密传输，Mac 侧端口 15432，服务端实际端口 5432。

```text
local   all         postgres                       peer
host    mercado     mercado_app   127.0.0.1/32     scram-sha-256
host    postgres    mercado_app   127.0.0.1/32     scram-sha-256
host    all         mercado_app   0.0.0.0/0        reject
host    all         mercado_app   ::/0             reject
```

- [ ] 启动 `sudo pg_ctlcluster 16 mercado start`。通过 `sudo -u postgres psql -X -p 5432 -d postgres` 交互创建角色与空库，禁止口令出现在命令行。确认 pg_trgm 可用，恢复归档时由应用库所有者创建。核对 postgres 库的公共建表权限和通知权限，不授予管理员权限。

```sql
\set ON_ERROR_STOP on
CREATE ROLE mercado_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
\password mercado_app
GRANT CONNECT ON DATABASE postgres TO mercado_app;
CREATE DATABASE mercado OWNER mercado_app TEMPLATE template0
  ENCODING 'UTF8' LC_COLLATE 'en_US.UTF-8' LC_CTYPE 'en_US.UTF-8';
REVOKE CONNECT ON DATABASE mercado FROM PUBLIC;
GRANT CONNECT ON DATABASE mercado TO mercado_app;
SELECT name, default_version FROM pg_available_extensions WHERE name='pg_trgm';
SHOW data_directory;
SHOW listen_addresses;
SELECT line_number,error FROM pg_hba_file_rules WHERE error IS NOT NULL;
```

- [ ] 验收仅有回环监听，数据库目录位于数据盘，重启服务后仍满足。用独立私有仓库配置备份和 WAL 归档，验证可恢复到演练时间点。核查无待处理的 SSH 重启或系统重启。

## 第 3 步　配置独立通道与应用目标保护

**新建**　Mac `~/.ssh/mercado_db`、`~/Library/LaunchAgents/local.odoo.db-tunnel.plist`、项目内 `deploy/mercado/optimization_worker/db_target.py` 及对应测试。

- [ ] 为数据库新建密钥和云端无管理权限的 `mercado-db-tunnel` 用户。公钥限制为 `restrict,port-forwarding,permitopen="127.0.0.1:5432"`。该账户使用下列专用 Match 配置。检查与既有 60-odoo-tunnel.conf 的包含顺序，使用 `sshd -t` 和 `sshd -T -C user=mercado-db-tunnel,host=localhost,addr=127.0.0.1` 核对后 reload，保留现有管理会话。验证其他地址转发与交互 shell 被拒绝，原 Web 转发仍在。

```text
Match User mercado-db-tunnel
    AuthenticationMethods publickey
    PasswordAuthentication no
    AllowTcpForwarding local
    PermitOpen 127.0.0.1:5432
    AllowStreamLocalForwarding no
    AllowAgentForwarding no
    X11Forwarding no
    PermitTTY no
    MaxSessions 0
Match all
```

- [ ] 手工验证以下通道。通过后将同样参数写入独立 launchd 的 ProgramArguments，使用绝对路径、RunAtLoad、KeepAlive、ThrottleInterval 15。先退出手工通道，避免抢端口。不能复用 Web 隧道密钥。

```bash
/usr/bin/ssh -NT -F /dev/null -i "$HOME/.ssh/mercado_db" \
  -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes \
  -o ExitOnForwardFailure=yes -o ConnectTimeout=10 \
  -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
  -L 127.0.0.1:15432:127.0.0.1:5432 mercado-db-tunnel@134.175.152.216
```

- [ ] 从另一终端执行 `target_db -c "$ID_SQL"`，确认 `mercado | mercado_app | 5432 | mercado-cvm-gz | f`。另对 postgres 库用同一非管理员角色实测 Odoo 通知。模拟断线、假目标、错角色和目标只读，确认拒绝启动，隧道恢复后再校验真实 SQL。光检查本地 15432 监听不够。
- [ ] 先为下表改动写失败测试。共享检查器按本机或云端两套明确配置逐项匹配，校验配置端口、角色、服务端口、库名、集群标识、恢复模式与读写状态，所有调用方使用同一判断。使用独立的本机/云端配置模板，原子替换生效配置。云端配置只更换连接和池大小，保留 dbfilter、data_dir、addons_path、代理和任务策略。

| 文件 | 具体处理和测试 |
|---|---|
| deploy/mercado/optimization_worker/odoo_launchd.py 及 tests/test_odoo_launchd.py | 本机模式保留 database.command。云模式禁止执行该脚本，只等隧道与目标校验，断线测试断言旧库未启动 |
| .local/check_database.py、.local/database.command | 增加目标身份检查，保留 19.0 与模块检查。云模式手工误点旧启动脚本也要拒绝 |
| deploy/mercado/scripts/cos/sync.py、test_sync.py、test_primary.py | 替换仅接受 5433 的校验。确保独立 COS venv 可导入无 Odoo 依赖的检查器，验证 LISTEN 重连、补偿、私有图片回读 |
| .local/sync_online_shop_access.py、.local/sync_shop_1584.py | 仅调整写入目标，保留令牌来源和店铺身份验证。用模拟令牌验证本机 5433 与云端 5432，不得误用转发端口作服务端口 |
| .local/verify_mcp.py、.local/create_mcp_identity.py、.local/provision_codex_worker.py | 核查 5433 断言，生产禁用不需要的身份创建脚本。不得在验收时重建身份 |
| deploy/mercado/scripts/run_effects_local.sh、run_title_publish_local.sh、run_detail_link_local.sh | 由 shell 在业务动作前校验当前目标，仅检查回环地址不够。禁止绕过校验直接启动 |
| deploy/mercado/tests/run_local_upgrade.py | 继续仅允许本地测试库，不把测试升级工具放行到云端 |

- [ ] 扫描运行目录、LaunchAgents、独立调度器及项目外令牌同步脚本中对 `5433`、`inet_server_port`、`PGPORT` 的引用。检查是否存在绕开 Odoo 的直接连接。单元测试须覆盖无配置、模式混用、缺少隧道、伪造本地端口及错误数据库均拒绝写。日志不得输出口令。

## 第 4 步　隔离演练和复用的迁移命令

**涉及文件**　`$OUT/mercado.dump`、`$OUT/SHA256SUMS`、云端 `/srv/mercado/incoming/$RUN`。下列命令在 Mac 上使用第 1 步变量。先演练一次，正式窗口再对空目标执行一次。

- [ ] 演练导出可以使用在线快照。演练源库仍在写入时，不将不同时间采集的计数当成数据损坏证据。需要精确对比时，先把同一个 dump 恢复到隔离的 Mac PostgreSQL 16 实例，再比对两个恢复结果。正式迁移必须先执行第 5 步停写。
- [ ] 建立函数。恢复前校验库身份、空库和归档摘要。使用云端本地 pg_restore，减少逐条建表的网络往返，失败即停。未运行 ANALYZE 前不做性能判断。

```bash
export_snapshot() {
  test ! -e "$OUT/mercado.dump"
  test "$(source_db -qAt -c "$ID_SQL")" = 'mercado|ubuntu|5433||f'
  "$PG/pg_dump" -w -h 127.0.0.1 -p 5433 -U ubuntu -d mercado \
    --format=custom --compress=1 --no-owner --no-acl --lock-wait-timeout=15s \
    --file="$OUT/mercado.dump"
  "$PG/pg_restore" --list "$OUT/mercado.dump" > "$OUT/toc.txt"
  (cd "$OUT" && shasum -a 256 mercado.dump > SHA256SUMS)
}
send_snapshot() {
  REMOTE="/srv/mercado/incoming/$RUN"
  cloud_admin "mountpoint -q /srv/mercado && mkdir -m 700 '$REMOTE'"
  scp -i "$HOME/.ssh/cvmgz.pem" -o BatchMode=yes -o IdentitiesOnly=yes \
    -o StrictHostKeyChecking=yes "$OUT/mercado.dump" "$OUT/SHA256SUMS" \
    "ubuntu@134.175.152.216:$REMOTE/"
  cloud_admin "cd '$REMOTE' && sha256sum -c SHA256SUMS && df -h ."
}
restore_empty_target() {
  test "$(target_db -qAt -c "$ID_SQL")" = 'mercado|mercado_app|5432|mercado-cvm-gz|f'
  test "$(target_db -qAt -c 'SELECT count(*) FROM pg_stat_user_tables')" = 0
  cloud_admin "cd '$REMOTE' && sha256sum -c SHA256SUMS && sudo -n -u postgres /usr/lib/postgresql/16/bin/pg_restore --exit-on-error --no-owner --no-acl --role=mercado_app -p 5432 -d mercado < mercado.dump"
  target_db -c 'ANALYZE'
  target_db -qAt -f "$SQL" > "$OUT/target.txt"
}
```

- [ ] 依次单独执行 `time export_snapshot`、`time send_snapshot`、`time restore_empty_target`，记录压缩大小、实际上传带宽、恢复时间、校验时间和磁盘低水位。失败的半成品库必须断开连接后隔离并重建空目标，禁止直接重跑覆盖。归档含业务密钥，仅允许受控主机保存，完成加密备份后按保留政策清理临时副本。
- [ ] 演练应用使用独立代码目录、配置、data_dir、filestore 副本、图片缓存、会话和 HTTP 端口，例如 127.0.0.1:18070。演练直接用隔离目录中 odoo-bin 指定演练配置启动，显式指定 --max-cron-threads=0，不通过固定生产端口的 launchd。保持数据库名 mercado。生产 .local 是符号链接，禁止演练目录链接回该路径。禁用 cron、真实 Worker、外发通知与生产 COS 写权限，外部发布和计费 API 全部模拟。对需要的历史原图使用只读访问或隔离缓存。
- [ ] 按设计的性能表压测。先用 SQL 统计定位 `deploy/mercado/addons/meli_optimization/models/optimization.py` 的 `_historical_retry_sources` 和 `models/workbench.py` 的 `workbench_overview`。若逐条查询得到确认，按公司分组批量读取，验证越权、缺失后继、链式重试、重复事件和归档状态下的结果等价。重跑压测，未达标则停留在源库。
- [ ] 验证应用启动、通知、三家店铺隔离、价格与销量显示、图库、附件、报告、任务领取和心跳。用测试数据模拟一次 COS 暂存、掉线、恢复和回读，检查 pending 与队列一一对应。生产 COS 原图只做读取。检查重连不会重复发起未知结果的请求。
- [ ] 执行一次第 7 步反向恢复演练，记录恢复时长。演练结束关停测试应用，确认目标库零连接，在云端管理会话从 postgres 库将演练库改名为唯一的 `mercado_trial_日期批次` 并禁止连接。按第 2 步仅重建空的 mercado，重新检查容量和标识。严禁把带测试写入的演练库转为生产。

**停机预算**　上传 2.0 GiB 归档在有效上行 10、20、50 Mbps 时理论约需 29、14、6 分钟，均不含导出、核对及恢复。正式窗口按实测停写准备、导出、传输、恢复、验证、重启之和乘 1.5，再预留回切时间。若预计会超出窗口，在恢复业务写入前退出。未实测前不承诺停机分钟数。

## 第 5 步　正式停写与切换

- [ ] 先确认数据盘、备份恢复、权限、性能和可回切性均通过。登记本次停机上限和最后允许放行时间。重新执行第 1 步创建新的 RUN 和 OUT。暂停外部 Web 入口和本地用户操作，停止新任务派发，暂停同步和自动发布。保留独立数据库隧道。按清单对 KeepAlive 进程使用 `launchctl bootout`，不可只杀 PID。
- [ ] 等有效租约的工作完成或安全停靠，逐条核对过期租约、平台已受理但未回执的任务。标记隔离清单，不能确认的任务不自动重发。先排空图片上传，再暂停 COS 四项服务。检查 pending 中的文件，不删除来源不明的文件。

```sql
SELECT task_type,state,count(*),
 count(*) FILTER (WHERE lease_expires_at > now() AT TIME ZONE 'UTC') AS active_leases
FROM meli_optimization_task WHERE state='running' GROUP BY task_type,state;
SELECT count(*) AS pending FROM mercado_cos_queue;
SELECT usename,application_name,state,count(*) FROM pg_stat_activity
WHERE datname='mercado' AND pid<>pg_backend_pid() GROUP BY 1,2,3;
SELECT count(*) FROM pg_prepared_xacts WHERE database='mercado';
```

- [ ] 卸载全部写入代理、Odoo 和直连脚本，保持源 PostgreSQL 运行供导出。确认业务会话、活动租约、待上传和未决事务为零，已记录无法自动重试的任务。建议在本机管理会话里临时轮换 ubuntu 数据库角色口令，仅供本轮导出 pgpass 使用，保留管理员恢复通道，禁止将维护口令写入生产配置。先备份原凭据并演练回切，轮换后重新确认无旧会话。用维护口令重测 source_db 后导出。若原库本机使用 trust，必须先收紧该库匹配的 pg_hba 规则并验证无口令不能接入，禁用绕开 TCP 的应用连接。维护期间监控新连接，回切时恢复原凭据和连接策略。
- [ ] 对停写后的 filestore、图片暂存、备份、模式文件和配置做一致性快照。用第 4 步函数重新导出。先检查两次清单一致，然后停本机 PostgreSQL，确认 5433 不再监听。转移和恢复只使用本轮归档。

```bash
source_db -qAt -f "$SQL" > "$OUT/source.txt"
export_snapshot
source_db -qAt -f "$SQL" > "$OUT/source-after.txt"
diff -u "$OUT/source.txt" "$OUT/source-after.txt"
launchctl bootout "gui/$(id -u)/local.postgresql.mercado"
for attempt in {1..30}; do
  if ! /usr/sbin/lsof -nP -iTCP:5433 -sTCP:LISTEN >/dev/null; then break; fi
  sleep 1
done
if /usr/sbin/lsof -nP -iTCP:5433 -sTCP:LISTEN; then exit 1; fi
status_code=0
"$PG/pg_ctl" -D "$LIVE/.local/postgres16" status || status_code=$?
test "$status_code" = 3
send_snapshot
restore_empty_target
diff -u "$OUT/source.txt" "$OUT/target.txt"
```

- [ ] 必须核对清单零差异，invalid_indexes、image_digest_errors、图片缺失关联数和上传队列均为 0。比对覆盖表行数、序列位置及 is_called、模块、任务分组、附件与图片映射、库内图片摘要。它不等同于所有列逐字节对比。对店铺授权有效期、订单最新业务时间、任务回执按不泄露凭据的方式另外核查。抽验关键商品查询排序和中文、西班牙文显示。
- [ ] 在 Odoo 启动前做最终决策。保留源库停止状态，原子替换 Mac 的 .local/odoo.conf，改为 `db_host=127.0.0.1`、`db_port=15432`、`db_user=mercado_app` 和新口令，权限 0600。保持数据库名 mercado、过滤器、数据目录、cos_direct 不变。检查 .local/check_database.py 与 COS 检查器身份一致。
- [ ] 从首次允许目标库产生业务写入起使用第 7 步的写后回切流程。Odoo 启动也可能写数据，启动后默认按写后处理。先恢复 Odoo 及必要的只读验证，再恢复 COS 上传和补偿，再逐个恢复 Worker、店铺同步、MCP 和用户入口，最后放开自动发布。每一步记录首个成功请求与目标库连接，若出现重复处理立即停止后续放行。

## 第 6 步　生产验收

- [ ] `target_db -c "$ID_SQL"`、云端 pg_stat_activity、应用诊断和 5433 停止状态一致。检查登录、工作台概览和详情、附件、商品图、图库分页与 WebSocket。公网备案问题单独跟踪，工作台验收使用 Mac 本机入口。
- [ ] 在真实业务授权范围内观察首笔新增图片，确认数据库仅保存元数据、COS 关联校验通过、队列清空，普通附件仍可读取。不得通过真实发布或订单修改来测试。检查店铺同步、在途任务及平台回执无重复。
- [ ] 观察首 30 分钟、2 小时、24 小时和第 7 天。验收连接数、P95、网络重连、任务心跳、COS 队列年龄、磁盘、归档和首次备份恢复。连续两轮性能不达标则冻结新增写入评估回切。数据不一致、错误目标、重复执行或备份失效立即冻结写入。

## 第 7 步　回切与故障处理

- [ ] **目标尚未产生新业务数据**。隔离云端目标并确认应用及 Worker 均已停止。恢复源库连接策略、原始配置和原有启动顺序，先启动 `.local/database.command`，再检查源库标识、清单与附件后恢复业务。若保存了维护规则，务必先解除其限制。
- [ ] **云端已经写入**。停止所有入口和写入，排空或保全 COS 队列及 pending，取最新云库清单、同一时点文件快照和新的全量归档。使用云端 PostgreSQL 16 的 pg_dump，校验 SHA-256 后加密传回 Mac。将该归档恢复到新建的隔离 PostgreSQL 16 实例，数据库仍命名 mercado，使用本地非超管角色并保留旧目录。比对云端与新恢复库清单和文件，再停止云端写入通道，将验证过的实例接到本机 5433 并更新 launchd 的数据目录和对应配置。确认旧实例不能自启，校验身份后逐个恢复服务。核对外部回执和令牌，禁止把旧队列全量重放。
- [ ] **云主机不可达且新写入无法确认**。保持停写，先恢复云端连接，或从私有备份和 WAL 恢复到最近可证明的时间点。先隔离原主库，记录可能缺失的时间窗和平台回执差异。涉及数据损失时由业务负责人决定恢复点，禁止直接把旧 Mac 库提升为主库。
- [ ] 完成后归档耗时、验收清单、故障与保留期限。不得将数据库明文、凭据、完整业务日志或含真实个人信息的测试材料提交 Git。

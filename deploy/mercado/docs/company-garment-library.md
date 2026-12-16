# 公司图库上线与回退手册

## 链接采集

在「公司图库」顶部粘贴 Temu、SHEIN 美国站或美客多墨西哥站商品详情链接，点击「开始采集」。任务进度显示在下方。公司图库与爆款图库共用链接解析、浏览器采集和原图下载流程，入库记录相互独立。

- 每次从顶部提交，原图和缩略图通过 COS 核验后都会新建一条记录。即使链接、颜色和图片完全相同，也可用列表中的记录编号区分。重试同一任务或重复发送同一请求只入库一次。
- 采集当前商品页主图库。页面颜色仅供参考，缺少颜色时显示「未知」。入库无需确认颜色，也不核对颜色与规格 ID、色块与首图的关系。旧版待确认任务可点「重试」继续入库。
- 只有从记录行点击「重新采集」才更新该记录。仅替换采集图，保留人工上传图。新批次完成前仍可使用上一版。
- 需要平台验证时，在任务行打开验证页，完成后点「验证后继续」。商品不可用、商品或刊登身份不符、图片不完整时不会入库。先检查链接，确认可正常打开后再重试。
- 此次调整保留历史记录和原有索引。存储字段 `color_key` 对新记录使用 `collect:<任务编号>`，重采沿用目标记录原键。原生 Chrome 需重载 Mercado Libre 0.2.5（含 Temu）和 SHEIN 0.4.5 采集器。

## 隔离验收记录

基线取业务提交 `500e24902`。原 ORM 247、工作台 Node 96、详情回执 4、构图计划 7 全通过。复测使用临时 PostgreSQL 16、独立数据目录、本机 Chrome 和合成小图。Odoo 测试禁外网，浏览器站点样本拦截网络。采集器读取固定回执，上传用临时 COS 表和本地缓存，生成端回传固定质检证据。只记录匿名计数和状态。

| 检查 | 观测 |
| --- | --- |
| 停止检查器 | 原图与缩略图均已模拟关联，关闭入口后新采集被拒，批次仍为 `waiting_cos`，没有主记录。未恢复时直接断言完成，实测 `waiting_cos != done`，292 项中仅此项失败 |
| 恢复 | 新事务调用正式检查器，首次命中并提交，第二次无任务。再次检查时开关仍为 0，原批次为 `done`，仅 1 个版本，关联公司图库且无爆款关联 |
| 历史 | 采集后混选一张原图、一张公司图，生成一个构图任务。重采入队后关闭开关，换版成功。新键提交被拒，原键重放返回原结果。历史计划摘要、任务载荷及旧图字节一致，旧任务质检成功且详情可读，新增爆款与图片发布请求均为 0 |
| 权限与搜索 | 只读与第二公司隔离，原入口仍可使用。标题中的 `%`、`_`、反斜杠按字面匹配，未命中对照记录 |
| 列表 SQL | 同一只读用户预热一次并清空 ORM 缓存，0、1、20、21、365 条时分别执行 3、4、4、4、4 次 SQL，1 到 20 条增量 0，阈值 3。列表 RPC 的 COS 读取次数为 0 |
| 列表网络 | 首次 `workbench_garments` 响应 9,288 字节、8.5 ms，首屏 11 次缩略图请求。原条件再次查询 9,289 字节、12.2 ms，新增 0 次。滚动至全页再请求 9 次，共 20 次，均为 `/300`，无原图请求 |
| 并发与幂等 | 日志确认 `TestGarmentGeneration.test_concurrent_duplicate` 实际执行。双游标同键提交，一次成功，一次并发冲突，重开事务得到相同任务，无重复生成 |
| 选图和质检 | Chrome 混选 2 张原图与 10 张公司图，确认 4 个构图的顺序与任务数。worker 测试验证靠后的同色依据也计入每个构图最多 9 张的上限，错色不得借重试或人工接受放行 |
| 回归 | Odoo 含 HTTP 与浏览器 320/320，12 次 Chrome 成功。工作台 Node 123/123，Python worker 全量 1266/1266，三平台离线页面 9/9，模拟 COS 12/12。上述套件无失败或跳过 |

列表网络单独使用 Chrome 159、1280×800 窗口和新浏览器配置。共 21 条合成记录，每条 2 张采集图，首页 20 行、40 个图片元素，每行两列共用首图。按浏览器 Resource Timing 记录 `workbench_garments` 的 `decodedBodySize` 和 `duration`，每轮清空计时条目，首图可见后等待 700 ms 统计媒体请求，再逐行滚动核对。冷、热分别指首次进入和同页点击查询，各测一次，未清空数据库页缓存。热查询实测较慢，单次采样仅作复核参考。

匿名记录对应 `test_rollout_disabled_mid_collection`、`test_history_survives_replacement`、`test_literal_wildcards`、`test_page_bounds_and_query_count`、`test_mixed_reference_dialog` 和 `test_nine_including_late_anchor`。用例在临时库内停止调用检查器，再通过其事务入口恢复。未操作系统服务。

扩展回归用例曾有 5 项在 `13129c482` 复现失败。更新后台模拟、按域名加载 Mercado 脚本，并单独断言 Temu 内容脚本及主机权限后，worker 全量 Node `*.test.cjs` 通过 293/293。发布前仍需核实真实扩展权限和选色回执。

旧版升级演练使用独立临时库，从 `500e24902` 升级到 `284b66b96`。合成的 6 条采集任务覆盖排队、运行、等待、失败、完成和取消。升级后任务编号与状态保持不变，按原请求键重放仍返回原编号。`destination` 列为非空，6 条均为 `bestseller`，公司图库为空，开关关闭。

### 复测方法

在隔离工作树根目录使用 Bash。Chrome 远程调试端口 55441 和测试 HTTP 端口 55440 须空闲，串行运行 Odoo。逐项检查执行数、`Starting`、浏览器成功标记、失败和跳过。COS SDK 使用已有独立环境，只给该测试命令增加包路径。

```bash
set -e
R=deploy/mercado
W="$R/optimization_worker"
D="$R/scripts"
PY=.venv/bin/python
export PYTHONPATH="$PWD:$PWD/$R:$PWD/$R/addons"
"$PY" "$R/tests/run_optimization_odoo.py" --http --browser
node --test "$R/tests/test_workbench_actions.mjs" "$R/tests/test_workbench_ui.mjs"
node --test "$W"/tests/*.test.cjs
"$PY" -m unittest discover -s "$W/tests" -v
"$PY" -m unittest discover -s "$R/tests" -p test_detail_link_browser.py -v
PYTHONPATH="$PYTHONPATH:$PWD/.local/cos-venv/lib/python3.13/site-packages" \
    "$PY" -m unittest discover -s "$D/cos" -p 'test_*.py' -v
git diff --check
```

## 发布窗口

### 1. 锁定运行目录、版本与服务

另开 Bash。先记录已验收的完整提交号 `RELEASE_SHA`、原提交、备份时间与恢复验证结果、数据库目标、原服务清单和 PID。备份要覆盖数据库、文件存储、暂存文件及运行配置。核实 COS 路由、访问权限、可用磁盘和上传进程。只保留脱敏记录，勿复制环境变量、密钥或实际回执。检查目标为已批准的本地实例或云端隧道，不能仅凭库名判断。

```bash
set -euo pipefail
cd /Users/hugo_1/Workspace/PythonProject/odoo
export PYTHONPATH="$PWD/deploy/mercado"
gui="gui/$(id -u)"
agents="$HOME/Library/LaunchAgents"
: "${RELEASE_SHA:?请先设置完整验收提交号}"
git status --short --branch
git log -1 --oneline
test "$(git branch --show-current)" = 19.0
test -z "$(git status --porcelain)"
test "$(git rev-parse --verify "$RELEASE_SHA^{commit}")" = "$RELEASE_SHA"
git merge-base --is-ancestor HEAD "$RELEASE_SHA"
.venv/bin/python -m optimization_worker.db_target
test "$(cat .local/image-storage/mercado.mode)" = cos_direct
launchctl list | grep -E 'local\.odoo\.(mercado|optimization-|cos-|garment-finalize)'
web=local.odoo.mercado
detail=local.odoo.optimization-detail-link
image=local.odoo.optimization-image-worker
finish=local.odoo.garment-finalize
uploader=local.odoo.cos-upload
stop_list=("$detail" "$image")
if launchctl print "$gui/$finish" >/dev/null 2>&1; then
    stop_list+=("$finish")
fi
stop_list+=("$web")
for label in "${stop_list[@]}" "$uploader"; do
    plist="$agents/$label.plist"
    plutil -lint "$plist"
    test "$(plutil -extract Label raw "$plist")" = "$label"
    test "$(plutil -extract WorkingDirectory raw "$plist")" = "$PWD"
    launchctl print "$gui/$label" | grep -E 'path = |working directory = |state = |pid = |last exit code = '
done
```

逐个核实已加载路径、工作目录、运行状态和 plist 与记录一致。若标签、管理方式或服务数量不同，先修正清单。不要重复启动未受 launchd 管理的进程。核实是否另有常驻写进程或采集、图像宿主，按原管理方式暂停并记录，避免旧代码读到新任务。数据库隧道与 COS 上传进程始终保留。

### 2. 定义开关和核验命令

在同一个 Shell 中定义。开关缺省关闭，首次安装不必预先写入。重复部署先执行 `set_garment_entry 0`。显式通知 Web 清理参数缓存，在浏览器强制刷新并复核能力响应。若关闭没有生效，先隔离提交入口，排查配置与缓存。

```bash
set_garment_entry() {
    case "${1-}" in 0|1) ;; *) return 2 ;; esac
    GARMENT_ENTRY="$1" .venv/bin/python odoo-bin shell -c .local/odoo.conf -d mercado --no-http --max-cron-threads=0 <<'PY'
import os
from odoo.tools import config
from optimization_worker.db_target import check_cursor
check_cursor(env.cr, config)
params = env['ir.config_parameter'].sudo()
value = os.environ['GARMENT_ENTRY']
if value == '1':
    from odoo.addons.meli_optimization.models.optimization import _image_mode
    if _image_mode(env.cr) != 'cos_direct':
        raise RuntimeError('COS 模式不符')
params.set_param('garment.enabled', value)
env.cr.commit()
env.registry.signal_changes()
print('garment.enabled', params.get_param('garment.enabled'))
PY
}
```

下方只读检查在升级前后各运行一次。升级前保存目的列是否存在及原总数，升级后核对列为 NOT NULL、无空值或未知值，首次升级原有记录全部归入 `bestseller`。重复部署按原分布逐项核对。检查参数默认为关闭，并核对等待数量、最长等待时间、队列重试和未决外部请求。只在运行目录中执行，不输出原始业务内容。

```bash
check_garment_state() {
    case "${1-}" in before|after|online) ;; *) return 2 ;; esac
    PHASE="$1" .venv/bin/python - <<'PY'
import os
from configparser import ConfigParser
from contextlib import closing
from optimization_worker.db_target import connect_checked

cfg = ConfigParser(interpolation=None)
cfg.read('.local/odoo.conf')
phase = os.environ['PHASE']
with closing(connect_checked(cfg['options'])) as db, db.cursor() as cr:
    def show(label, sql):
        cr.execute(sql)
        rows = cr.fetchall()
        print(label, rows)
        return rows

    show('目标', 'SELECT current_database(), current_user, inet_server_port(), current_setting(\'cluster_name\')')
    show('模块', "SELECT state, latest_version FROM ir_module_module WHERE name='meli_optimization'")
    tables = show('COS表', """SELECT to_regclass('mercado_cos_link'), to_regclass('mercado_cos_object'),
        to_regclass('mercado_cos_queue')""")
    if not all(tables[0]):
        raise SystemExit('缺少 COS 表')
    show('COS待传/重试/最早入队', """SELECT count(*), count(*) FILTER(WHERE attempts>0), min(created_at)
        FROM mercado_cos_queue""")
    show('任务', """SELECT task_type, state, count(*) FROM meli_optimization_task
        WHERE state IN ('queued','running','waiting') GROUP BY 1,2 ORDER BY 1,2""")
    show('待核对外部请求', """SELECT state, count(*) FROM meli_optimization_external_request
        WHERE state IN ('unknown','dispatched') AND retry_superseded IS NOT TRUE GROUP BY 1""")
    show('采集总数', 'SELECT count(*) FROM meli_optimization_detail_link')
    show('采集状态', 'SELECT state, count(*) FROM meli_optimization_detail_link GROUP BY 1')
    show('爆款记录', 'SELECT count(*) FROM meli_optimization_library')
    show('图片发布', 'SELECT state, count(*) FROM meli_optimization_image_publication GROUP BY 1')
    gate = show('开关', """SELECT COALESCE((SELECT value FROM ir_config_parameter
        WHERE key='garment.enabled'),'0')""")
    expected = '1' if phase == 'online' else '0'
    if gate != [(expected,)]:
        raise SystemExit(f'{phase} 阶段要求 garment.enabled={expected}')
    column = show('目的列约束', """SELECT attnotnull FROM pg_attribute
        WHERE attrelid='meli_optimization_detail_link'::regclass AND attname='destination' AND NOT attisdropped""")
    if phase == 'before' and not column:
        raise SystemExit(0)
    if column != [(True,)]:
        raise SystemExit('目的列缺失或可为空')
    show('目的分布', 'SELECT destination, count(*) FROM meli_optimization_detail_link GROUP BY 1')
    bad = show('目的异常', """SELECT count(*) FROM meli_optimization_detail_link
        WHERE destination IS NULL OR destination NOT IN ('bestseller','garment')""")
    if bad != [(0,)]:
        raise SystemExit('采集目的异常')
    show('公司图库待核验', """SELECT kind, count(*), min(cos_started_at), min(next_check_at) FROM (
        SELECT '采集' AS kind, cos_started_at, next_check_at FROM meli_optimization_detail_link
        WHERE destination='garment' AND state='waiting_cos'
        UNION ALL SELECT '上传', cos_started_at, next_check_at FROM meli_optimization_garment_upload
        WHERE state='waiting_cos') AS pending GROUP BY 1""")
PY
}
```

### 3. 停写、升级与重启

暂停新提交，执行 `check_garment_state before`。待采集、生成、上传、发布和其他写任务收尾。对等待、失败和状态未知的外部请求逐项查证。不得盲目重发。确认无在途写入、未解决的外部请求或队列积压，再停机。任何步骤异常立即停止推进，记录停到的服务及错误。

```bash
for label in "${stop_list[@]}"; do
    launchctl bootout "$gui/$label"
    echo "已停 $label"
done
```

核实旧 PID 已退出，隧道和上传仍健康。禁止降级或混用采集器。

```bash
test -z "$(git status --porcelain)"
git merge --ff-only "$RELEASE_SHA"
test "$(git rev-parse HEAD)" = "$RELEASE_SHA"
.venv/bin/python -m optimization_worker.db_target
.venv/bin/python odoo-bin -c .local/odoo.conf -d mercado -u meli_optimization \
    --stop-after-init --no-http --max-cron-threads=0
check_garment_state after
```

核对升级日志、模块 `installed`、记录数和服务目标。首次升级必须满足“升级后爆款目的数量等于升级前采集总数、公司图库目的数量为零”。失败时保持停写，禁止直接用 SQL 补写或清表。重新加载运行目录 `deploy/mercado/optimization_worker/` 下的 `chrome_extension` 和 `shein_extension`。检查加载路径、实际脚本与验收版本一致，核对权限及原生消息连接，关闭旧采集页，重新打开样本页。扩展版本号相同也要重载。

```bash
launchctl bootstrap "$gui" "$agents/$web.plist"
curl --retry 10 --retry-connrefused --retry-delay 3 -fsS --max-time 10 http://127.0.0.1:8069/web/health
```

确认 HTTP 200 且 JSON 的 `status` 为 `pass` 再继续。完成检查器安装脚本核对已有 plist 的归属并加载服务。

```bash
.venv/bin/python deploy/mercado/scripts/install_garment_finalize.py
launchctl bootstrap "$gui" "$agents/$image.plist"
launchctl bootstrap "$gui" "$agents/$detail.plist"
for label in "$web" "$finish" "$image" "$detail" "$uploader"; do
    launchctl print "$gui/$label" | grep -E 'path = |working directory = |state = |pid = |last exit code = '
done
check_garment_state after
```

核实各重启服务换了 PID，工作目录和日志路径与 plist 一致。检查 `.local/garment-finalize-{agent,worker}.log`、`.local/detail-link-worker.log` 以及 Web、图片与 COS 的错误日志，无重复启动、回滚循环或错误目标。开关仍为 0 时先检查爆款入口、旧计划和旧任务可读，原有操作可用。确认刷新后没有公司图库入口。

### 4. 受控验收

仅在以上各项通过后执行 `set_garment_entry 1`。限制窗口内的操作人员，开关对公司 1 生效，并非单用户白名单。刷新后检查 `workbench_garment_capabilities`，编辑者两个值均为真，只读用户只有 `enabled` 为真，第二公司两个值均为假。逐项登记时间、环境、匿名样本编号、前后计数、结果和复核人。下列项目均待实测，任一失败立即回退。

生成前先核对当前商品的颜色变体。手动快照表单未采集颜色，快照缺少唯一可靠的目标色时，系统会阻止新版生成。请先同步能确定颜色的商品快照，再重新选图。同色依据不能代替目标商品颜色。

1. 公司 1 逐站验证 Temu、SHEIN US、Mercado Libre MX 的 HTTPS 商品页。核对刊登和主图库图片顺序。无颜色、规格与颜色不匹配、色块与首图不一致均应能入库。同链接连续提交两次应得到不同记录编号，重试同一请求不增加记录。仅重新采集第一条，核对第二条版本不变，爆款数量不增加。
2. 人工上传一张合规图片（JPEG、PNG、WebP，最多 8 MiB）。验证原图与独立缩略图都已关联到公司 1 的 COS 对象，摘要、大小、对象键、验证时间和权限正确。不能只凭队列变空确认。重采后人工图仍在，旧版引用可读。只读用户不能增删或生成，切到第二公司不能访问第一公司的记录和媒体。
3. 用浏览器 Network 核对每页最多 20 条，只加载缩略图 `/300`，点击放大后才请求大图。记录相同筛选的首次与重复查询耗时和响应体积。检查翻页、搜索和切换记录后选图不会串用。
4. 取得真实生成额度与样本授权后，选择黑色目标商品、一张白色背图和已人工核对的同色依据，混选当前原图与公司图。选一条爆款记录中的正背两张构图，确认仅两个任务。逐张对照原图核验目标黑色、正背结构与质检证据。每张实际参考图均在勾选集合内，同色依据占用 1 至 9 张限额之一。错色不能通过，证据不足应转人工。禁止提交发布。
5. 执行 `check_garment_state online`，检查待处理量回落、历史计划未变、无重复任务、无新增爆款或发布请求。验收记录完整后再开放日常提交。

### 5. 失败处理和回退

- 遇到串色、串库、越权、错误通过、旧版丢失、重复生成、队列异常或版本混用，立即执行 `set_garment_entry 0`，暂停新操作并刷新。确认能力均为假，已打开的旧页面也不能新提交。执行 `check_garment_state after`。关闭开关会保留授权读取、取消、已有任务收尾和历史重试。
- 发现异常批次先暂停对应消费者或按任务取消。仅对可确认的任务继续收尾。检查器空闲约 5 秒轮询，等待退避为 5、10、20、40、60 秒，30 分钟超时。对照待查时间、队列重试与关联记录定位。恢复同版检查器后确认同批只切一次版本。已过期需人工复核后重试，暂存丢失时重新选择人工文件或让采集器重新下载。保留原请求键，结果未知先核对宿主记录。
- 升级前失败，确认仍处于原版本和原库状态后，按原清单仅恢复原本运行且已停止的服务，先 Web 后消费者。快进后若未完成升级，保持停写，先核实源码与库状态。升级开始后按可能已部分生效处理，保留兼容版本修复。禁止用旧采集器处理新任务、降级读取方、删历史明细、清空队列、删除 COS 对象或覆盖正式库。
- 再核对 Web 健康、原爆款采集和旧计划、服务 PID、待处理量及异常请求。确认原业务可用再恢复日常操作。保留故障时间线和脱敏证据，重新开启须再次通过上述核验。

# SHEIN US 首页证据自动提交发布手册

仅更新 19.0 上的 Python 研究服务和它的用户级 LaunchAgent。无需升级模块、重载扩展或重启 Web。不备份数据库或本地账本。只保存原 plist、版本号及配置校验值，目录权限 700，文件权限 600。

## 发布前

1. 在已测试的开发工作树固定 NEW。正式目录 R 必须位于 19.0，获取远端后检查两边工作树干净、原 HEAD 与 origin/19.0 都是 NEW 的祖先。检查从原 HEAD 到 NEW 的文件清单，仅允许本次评审的 Worker、测试和文档。
2. 使用 db_target.expected_identity 和 connect_checked 校验 CLOUD，开启只读事务。按任务和外部请求状态核对在途任务、未知回执与最近写入。检查图库、详情采集及各服务 SQLite 账本中未完成 runs 和未退休 requests。逐一排查历史例外，禁止沿用旧名单、清理旧记录或跳过未决研究写入。发现变化立即停止切换。
3. 记录正式 Web 和研究服务 PID、工作目录与 SHEIN 配置，确认 scoped=1，四组 all，排名 489,490，批量 1，排序 single。设置 DOMAIN 为 gui/当前用户 UID，RESEARCH 为 local.odoo.optimization-research-host。PLIST 是 ~/Library/LaunchAgents 对应文件。导出 R 和 RESEARCH。
4. 以下代码用正式虚拟环境的 Python 运行，依次传入 v5 或 off 和 PLIST 绝对路径。标准输出为同目录已验证的临时文件路径。只有调整一个键的预期差异才允许安装。

```python
import os, pathlib, plistlib, stat, sys, subprocess, tempfile
scope, src = sys.argv[1:]
if scope not in ('v5', 'off'):
    raise SystemExit('Invalid scope')
path = pathlib.Path(src)
info = path.lstat()
assert stat.S_ISREG(info.st_mode) and info.st_nlink == 1
assert info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o600
old = path.read_bytes()
doc = plistlib.loads(old)
assert doc['Label'] == os.environ['RESEARCH'] and doc['WorkingDirectory'] == os.environ['R']
env = doc['EnvironmentVariables']
assert env['OPTIMIZATION_RESEARCH_SCOPED'] == '1'
assert env['SHEIN_FOUR_GROUP_SNAPSHOTS'] == 'all'
env['SHEIN_AUTO_ROUND_SUBMIT'] = scope
with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
    tmp.write(plistlib.dumps(doc))
    tmp.flush()
    os.fsync(tmp.fileno())
stage = pathlib.Path(tmp.name)
try:
    subprocess.run(['/usr/bin/plutil', '-lint', '-s', tmp.name], check=True)
    assert plistlib.loads(stage.read_bytes()) == doc and path.read_bytes() == old
    print(tmp.name)
except BaseException:
    stage.unlink()
    raise
```

## 切换

再次确认空闲后执行 `launchctl bootout "$DOMAIN/$RESEARCH"`。等待旧 PID 完全退出，再做相同的空闲检查。核实原 HEAD、配置校验值和工作树，执行 `git -C "$R" merge --ff-only "$NEW"`，确认 HEAD 相同。用 os.replace 原子安装临时文件，执行 `launchctl bootstrap "$DOMAIN" "$PLIST"`。若中途失败且尚未启动新版，恢复原 plist 并启动原配置，保留兼容代码。核对新 PID、目录、启动日志中的 v5、原有四组和排序配置、Chrome 与视觉及回传能力，同时检查原 Web PID 和 /web/health。

## 首单与跟踪

使用工作台权限在同公司创建一条新 SHEIN US 独立采集，明确人群和款式，目标 1 件、最低销量 100、普通单排序。只启动一次，禁止旧版对照。确认新快照 V5、封存摘要、绑定 auto_round_version=1，记录任务、租约、查询和导入结果。每轮按 request、checkpoint 和查询序号读取 invocation_telemetry 的 round 事件，按同一次调用的 elapsed_ms 相减。

| 区间 | 复核 |
| --- | --- |
| round_ready 至 submit_start | 健康环境建议不超过 1 秒 |
| submit_start 至 upload_start | 租约、范围校验与准备 |
| upload_start 至 receipt_confirmed | 原始上传及回执核对，未知时留空 |
| receipt_confirmed 至 round_outcome | 自动分流与本轮收尾 |
| 后续图库及整单 | 对照任务、图库、图片数量及工作台，检查延迟有无转移 |

核实同一搜索调用完成自动提交，没有单独的 submit_staged。达到目标且所有图库已确认才可宣告非空路径通过。所有词无结果只能验收空轮。通过后正常推送 19.0 并核对远端 SHA，禁止强推。发布后 5 分钟、30 分钟和下一业务日复核延迟、续租、重复写入及错误，满 20 个有效轮次再分组报告中位数和 P95。

## 停用与恢复

重复写入、错归属、越权、错误提前结束或连续超时立即暂停受影响入口，隔离异常请求。先对账，排空安全请求，再以上方步骤设置 off，只重启研究服务。已接管任务不得退回手动提交。已确认的图库可以继续，未知上传查原回执，未提交的请求保留待核实。不得清账、删图、替换原观察时间或调整 V5 词表。服务启动失败优先恢复原 plist。仅在无新状态依赖时才考虑经审阅的逆向代码提交。

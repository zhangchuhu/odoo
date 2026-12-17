# Mercado Libre 多店铺授权同步

## 日常操作

在链接优化工作台打开「店铺授权管理」。只有当前公司的店铺管理员可用。时间按北京时间显示，命令行和数据库用 UTC。

| 操作 | 作用 |
| --- | --- |
| 刷新 | 读取本机业务库 |
| 核对线上映射 | 比较公司、主账号、站点卖家、站点、物流方式和版本，只取元数据 |
| 立即同步 | 重新取该店的访问令牌，验证主账号和站点关系，不触发 OAuth 轮换 |
| 同步全部已启用店铺 | 逐个验证和提交，失败店铺单独记录 |
| 暂停同步 | 停止该店的定时和按需拉取。线上照常刷新，已验证的旧令牌可以用到到期前两分钟 |
| 启用同步 | 恢复本机同步并立即执行一次 |
| 线上重新授权 | 在授权服务器打开对应店铺的 OAuth 页面。先核对当前登录的卖家账号 |

正常情况下，线上每 5 分钟检查一次，距离上次刷新满 3 小时或剩余有效期不足 1 小时即轮换。
Mac 登录后由 launchd 每 5 分钟检查版本。睡眠、断网或数据库隧道断开会延迟同步。
检查时间表示同步尝试，最近同步表示凭据写入，核验时间表示向平台验证身份，三者允许不同。
版本不变时默认每小时复核一次。业务调用在凭据不可用时会尝试补拉，受暂停和退避限制。

## 运维命令

在 Mac 的 Odoo 部署根目录执行。以下操作不会发布商品。

```sh
export PYTHONPATH=deploy/mercado
.venv/bin/python -m optimization_worker.token_sync status
.venv/bin/python -m optimization_worker.token_sync check
.venv/bin/python -m optimization_worker.token_sync sample --all
.venv/bin/python -m optimization_worker.token_sync sync --shop-id 1584 --force
launchctl print "gui/$(id -u)/local.odoo.mercado-token-sync"
```

日志在 `.local/token-sync.log` 和 `.local/token-sync-errors.log`。
退出码 0 表示本次检查通过，1 表示有异常店铺，2 表示进程锁、配置或执行异常。
检查版本使用 `comparison`，本机状态使用 `status`。样本检查会读取店铺下一件商品，空店可能返回 `no_sample`。

## 接入其他店铺

1. 两端安装 `meli_token_sync`。只在授权服务器启用定时任务「Mercado Libre · 多店铺授权刷新」。确认旧脚本和其他调度没有同时轮换店铺凭据。
2. 线上完成 OAuth，在两端核实公司、主账号、站点卖家、站点、物流方式。当前 SSH 导出器限定公司 1 和数据库 mercado。跨公司接入需另设隔离的导出范围和密钥。
3. 仅针对已核实的新店铺，在授权服务器的 Odoo 管理 shell 执行以下操作。将 REMOTE_ID 设为线上记录的整数 ID。若无法确认授权时间，应先重新授权。已有 source 不可重新初始化版本。

```python
shop = env['meli.independent.store'].browse(REMOTE_ID).exists()
shop.ensure_one()
assert shop.company_id == env.company and shop.company_id.id == 1
assert not shop.token_role and shop.state == 'connected' and all(shop._identity().values())
assert shop.authorized_at and shop.refresh_token and shop.access_token
shop.write(dict(token_role='source', token_enabled=True, token_binding=shop._identity(),
                token_version=1, token_rotated_at=shop.authorized_at, token_status='unverified'))
env.cr.commit()
shop._refresh_source()
shop.invalidate_recordset()
print(shop.id, shop.token_version, shop.token_status)
```

4. 首次部署需在 Mac 配置 `~/.config/meli-token-sync/ssh_config` 中的 `meli-token-source`，验证服务器主机密钥。线上将专用公钥限制为 `restrict` 和强制执行虚拟环境的 `python -I` 运行本模块的 `export.py`。禁用交互登录。不要在终端直接运行导出器或记录响应正文。
5. 线上状态为 healthy 后，在 Mac 将 LOCAL_ID 和 REMOTE_ID 设为已核实的编号。绑定前检查本机店铺已有正确的身份和 connected 状态。先绑定，再启用。首次成功写入会清空该店铺在业务库的刷新令牌。

```sh
.venv/bin/python -m optimization_worker.token_sync bind --shop-id "$LOCAL_ID" --remote-id "$REMOTE_ID"
.venv/bin/python -m optimization_worker.token_sync enable --shop-id "$LOCAL_ID"
.venv/bin/python -m optimization_worker.token_sync check --shop-id "$LOCAL_ID"
.venv/bin/python -m optimization_worker.token_sync sample --shop-id "$LOCAL_ID"
```

6. 登录代理仅首次安装时执行 `.venv/bin/python -m optimization_worker.token_sync_launchd install`。已有代理自动发现新增店铺。

## 异常和回退

- `identity`、`version_regression`、`version_conflict` 时核实两边的店铺和版本。禁止改低版本或借用其他店铺凭据。
- `pending` 短暂出现可等待下一轮。持续 pending 或出现 `unknown` 表示没有确认兑换结果，检查线上状态，必要时重新授权。不得重放旧刷新令牌。
- `invalid_grant` 需要线上重新授权。`invalid_client` 先核对线上应用配置。`unverified` 会等待平台核验，核验通过后再导出。
- `ssh_*` 时检查网络、主机指纹和受限密钥。数据库连接失败时检查隧道。恢复后执行 check 和 sync，核对最近记录。
- 暂停所有自动拉取可执行 `.venv/bin/python -m optimization_worker.token_sync_launchd stop`。这不会关闭业务按需拉取，完整暂停还需逐店关闭同步。保留线上刷新任务和最新凭据，禁止从旧备份恢复已轮换令牌。

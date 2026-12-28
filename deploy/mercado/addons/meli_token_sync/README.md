# 本土店刷新中断恢复

仅适用于授权端本土试点店铺。刷新进程在提交轮换意图后中断，可能留下 `pending`。无法确认请求是否已发出时，禁止重试原刷新令牌，禁止回写旧凭据。

1. 在授权服务器以管理员身份启动独立 Odoo shell，使用与服务相同的配置和数据库。用核实过的授权端记录编号替换 `REMOTE_ID`。只查看以下非敏感状态。不要打印完整店铺、令牌或会话。

   ```python
   shop = env['meli.independent.store'].browse(REMOTE_ID).exists()
   shop.ensure_one()
   print(shop.seller_id, shop.token_status, shop.token_version, shop.token_checked_at)
   incident = shop.token_attempt
   ```

2. 确认该店没有正在执行的刷新，核对卖家 ID、版本和最后检查时间（UTC）。已是 `unknown` 时直接发起新授权。`unverified` 由后台复核新凭据。只有持续 `pending` 至少 5 分钟时才执行下方命令。将 `EXPECTED_SELLER` 替换为核对过的卖家 ID 字符串，将 `EXPECTED_VERSION` 替换为核对过的整数版本。

   ```python
   shop._reconcile_local_refresh(EXPECTED_SELLER, EXPECTED_VERSION, incident)
   ```

3. 返回 `True` 表示独立事务已提交。命令以店铺行锁复查本次意图，将状态改为 `unknown`，取消该店未完成的旧浏览器授权，保留原凭据和版本，禁止导出及自动轮换。若锁冲突或校验失败，退出 shell，重新核对状态。不要手工清空字段。检查最新状态时使用新会话，避免读取原事务快照。
4. 在授权端对同一店铺发起全新浏览器授权。核实卖家不变、版本恰好增加 1、状态为 `healthy`。若原先已暂停同步，再由管理员确认卖家并启用。最后在业务端核对同步版本和身份。

此操作不进行平台请求。无需提供授权码、应用密钥或任何令牌作为命令参数。

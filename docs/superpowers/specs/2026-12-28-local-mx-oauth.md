# 墨西哥本土店接入范围与验收

当前交付仅含代码、配置模板和隔离测试。最新出口地址及未验收事项见[运行说明](../../../deploy/mercado/docs/mx-egress.md)。

基线为 Odoo 19.0 的 `cccc9eaca`。目标是让墨西哥本土店完成浏览器授权、后台续期、业务库同步、商品与近 7 天订单读取。所有本土店的服务端 Mercado Libre 请求必须从 `43.130.111.198` 发出。已有 4 家跨境店的 OAuth、令牌绑定、出口、店铺选择和发布流程必须保持可用。

## 角色和边界

| 位置 | 职责 |
|---|---|
| `rongzhi.site` 业务端 | 工作台、业务店铺、同步访问令牌、只读 API、优化批次 |
| `erp.yingshi.dev` 授权端 | Odoo 管理员会话、发起授权、处理回调、保存和刷新凭据、按授权导出 |
| `43.130.111.198` 出口 | 与授权端同机的受限 CONNECT 代理，业务端经加密隧道接入，仅转发到美客多 API，业务 TLS 终点仍是美客多 |
| 操作人员浏览器 | 在同一浏览器会话完成授权端登录、卖家同意和回跳。若登录也要求墨西哥 IP，整段使用当地受控浏览器 |

以业务库公司 1 的配置及 [工作台入口](../../../deploy/mercado/addons/meli_optimization/static/src/workbench.xml#L877) 为依据，建议复用 `https://erp.yingshi.dev/meli_login`。授权端运行版本、开发者应用配置、真实出口及权限待联调。账户类型用 `global/local`，站点均可能为 MLM，Full 也不能作为分流依据。本土卖家只有一个真实 ID。第一阶段不开放本土店平台写入、广告、促销、物流及未经验证的旧连接器。

## 验收标准

- 本土应用能授权，固定回调、一次性 state、PKCE 和卖家归属检查都生效。错误账号、回调重放及并发回调不会写错或重复兑换。
- 授权端只允许一个刷新者，业务端只存 Access Token。首次同步、重新授权和至少一次正常轮换后两端版本相同。
- 双端断开墨西哥出口后，本土店无任何直连或默认代理回退；跨境店仍可读取。代理不保存令牌。
- 先用 1 家本土试点店验证样本商品与订单，再核对库存 > 15、近 7 天已付款订单数 < 5 的结果。数据缺失必须单独标记。
- 保留已授权身份、令牌版本和变更审计，可逐店停用。首次试点不上传图片、不改商品、不触发商品发布。

## 依据

[Mercado Libre 授权与刷新](https://developers.mercadolibre.com.mx/en_us/authentication-and-authorization)规定固定回调与刷新令牌轮换。按[官方快速接入](https://developers.mercadolibre.com.mx/es_mx/primeros-pasos-in-house)配置应用权限和 PKCE。回调重放、重定向及日志保护参考 [RFC 9700](https://www.rfc-editor.org/rfc/rfc9700.html)。现有运维流程见[多店铺授权同步](../../../deploy/mercado/docs/store-token-sync.md)。

# 墨西哥本土店 OAuth 回调与接入实施计划

当前交付仅含代码、配置模板和隔离测试。最新出口地址及未验收事项见[运行说明](../../../deploy/mercado/docs/mx-egress.md)。

> 执行时可使用 `executing-plans` 按复选框推进。授权端、业务端分别验收，发布操作单独授权。

**目标**　先完成一个本土店的首次授权、续期和业务同步，再开放商品、库存和订单只读筛选。

**架构**　复用现有 Odoo source/replica，两端都通过墨西哥出口调用平台。本土 API 客户端绑定店铺身份，默认禁止未经适配的业务。回调由授权端处理，业务端无需接收 code。

**技术栈**　Odoo 19、PostgreSQL、Python requests/http.client、WireGuard、Squid、受限 SSH、Mac launchd。

**需求与验收**　[本土店接入范围](../specs/2026-12-28-local-mx-oauth.md)。以下路径以 `deploy/mercado/` 为基准，命令在仓库根目录运行。`A/` 代表 `deploy/mercado/addons/`。新增的字段、命令、环境变量和测试入口都在对应步骤实现后使用。

## 共用约束

- 基线 `19.0@cccc9eaca`。本期仅公司 1、MLM、一个试点店、一个固定出口。禁止修改现有四家跨境店的身份、出口和令牌。先在独立开发分支和一次性数据库测试。
- 回调固定为 `https://erp.yingshi.dev/meli_login`，无尾斜杠，无动态参数。浏览器 GET 回跳附带的 code 和 state 由平台添加。禁止将凭据放入跳回业务端的链接。
- 本土店的换码、校验、轮换、同步复核、读取均经 `mx_01`。用户浏览器、SSH 同步、数据库及其他业务网络不修改默认路由。
- 每项任务先运行新增测试确认按预期失败，再实现，复跑通过后按任务提交。生产验收只读，不拿真实令牌跑自动化测试。

## 重点风险

| 场景 | 预期结果 | 测试归属 |
|---|---|---|
| 同一浏览器同时开两家店 | 互不覆盖，不串店 | T3 |
| 代理失效或 NAT 出口变化 | 本土请求被拦，跨境正常 | T1、T2 |
| 未授权的本地新店没有远端编号 | 经管理员确认关联，禁止凭名称匹配 | T5 |
| 换码或刷新后响应丢失 | 不重放，不导出未核验凭据 | T3、T4 |
| 旧绑定缺少新字段 | 旧跨境店仍可用，本土店拒绝降级 | T4 |

## T0　确认外部条件与测试入口

- [ ] 授权端核对实际 Odoo 版本、addons 路径、独立店铺模块、`meli_token_sync` 安装状态、SSH 强制命令实际指向的 `export.py`、刷新 cron 和外层代理。比对本仓库 `A/meli_accounts/controllers.py` 和 `A/meli_token_sync/`，部署前解决两端代码差异。业务库配置无法证明授权端已运行同一提交。
- [ ] 在开发者后台确认现有应用能否授权 MLM 本土卖家。建议本土店独立应用，登记上述完整 Redirect URI，开启 PKCE S256，申请用户、商品及订单只读所需权限。记录非敏感 App ID 和核验结果。授权入口候选为 `https://auth.mercadolibre.com.mx/authorization`，需以本土应用实际生成的链接和一次测试登录为准，禁止直接沿用 Global Selling 地址。
- [ ] 授权端安全配置注入 `MELI_MX_CLIENT_ID`、`MELI_MX_CLIENT_SECRET`，业务端仅配置相同公开 ID。不要覆盖 `res.company.mercadolibre_*`。双端分别配置 `MELI_NODE_ROLE=source|replica`、`MELI_MX_PROXY_URL`。本土能力开关 `MELI_MX_ENABLED` 与 `MELI_MX_READ_ENABLED` 默认均关闭。双端用受管配置 MELI_MX_PILOT_STORE_IDS 各自指定本站试点记录 ID，空列表禁止本土业务；建店页允许管理员创建待授权记录。开启认证前先部署禁止旧调用的保护。
- [ ] 扩展 `tests/run_optimization_odoo.py` 增加 `--mx-auth`，沿用临时 PG 集群、独立数据目录和网络拦截，安装并按标签运行 `meli_accounts,meli_token_sync,meli_bff,meli_optimization`。现有默认只安装优化模块，不能证明同步模块被测试。检查实际运行测试类名。新增 Odoo 测试都在对应 `tests/__init__.py` 导入。
- [ ] 定义回归命令。每次看退出码、失败数和执行用例数。HTTP 用例需要 `--http`。此处不调用正式库。

```bash
cd /Users/hugo_1/Workspace/PythonProject/odoo
git status -sb
.venv/bin/python deploy/mercado/tests/run_unit.py
.venv/bin/python deploy/mercado/tests/run_optimization_odoo.py --http --mx-auth
```

## T1　建立墨西哥专用出口

- [ ] 在 `docs/mx-egress.md` 记录主机系统、固定公网 IPv4 所属网卡、NAT、WireGuard 端口、防火墙和服务管理方式。先核对网段冲突。授权端与出口同机，使用 `10.88.0.1`。业务端 `10.88.0.3` 仅路由 `10.88.0.1/32`，出口仅绑定对端 `10.88.0.3/32`。两端分别持有私钥。不要接管默认路由。
- [ ] 先验证代理未对公网开放。在出口配置 Squid，仅绑定 `10.88.0.1:3128`，只允许两端隧道 IP 使用 CONNECT 到 `api.mercadolibre.com:443`，其余拒绝。禁用 TLS 解密、缓存、请求头与正文记录。限制外部防火墙，禁止公网 3128。照 [RFC 9110 CONNECT](https://www.rfc-editor.org/rfc/rfc9110.html#name-connect) 限制目标。
- [ ] 确认固定 SNAT 或独立固定公网 IPv4，禁用备用出口与非预期 IPv6。检查出口实际地址时，仅临时允许自有 HTTPS 回显域名，分别在两台客户端经代理验证来源均为 `43.130.111.198`，随后移除临时白名单。配置出口自检，地址偏离或健康证据过期即阻断代理。保留时间和来源 IP，禁止携带令牌。健康检查不能替代固定出口约束。
- [ ] 两端分别运行下方无凭据探针。要求 CONNECT 200、目标 TLS 校验成功、收到平台 HTTP 响应，未认证返回 401/403 仅说明链路可达。对非白名单域名的 CONNECT 必须拒绝。停用试点隧道后本土客户端必须失败。

```bash
curl --noproxy '' --proxy http://10.88.0.1:3128 --connect-timeout 8 --max-time 20 \
  --silent --show-error --output /dev/null \
  --write-out 'CONNECT=%{http_connect} HTTP=%{http_code} TLS=%{ssl_verify_result}\n' \
  https://api.mercadolibre.com/users/me
```

## T2　模型与请求隔离

- [ ] 在 `tests/test_adapter.py` 增加 `test_local_requires_mx_route`、`test_local_connect_does_not_fallback`、`test_global_proxy_unchanged`。交错并发两类店铺，验证请求目标、原始查询串、TLS 主机、代理错误后直连次数为 0。运行 T0 单测。
- [ ] 修改 `A/meli_accounts/models.py` 和 `views/accounts.xml`。扩展 `account_type=global|local`，默认 global。新增只读受控字段 `oauth_app_id`、`egress_code`，本土固定 mx_01。已绑定后禁止通过普通 RPC 改类型、公司、卖家、应用或出口。保留原卖家唯一性检查，并发首次绑定按卖家加事务锁后复查。新增 `_effective_seller_id()`，本土返回 seller_id，跨境返回 marketplace_seller_id。
- [ ] 新增 `A/meli_platform_adapter/routing.py`，提供 `route_for(store) -> Route`。按受信店铺记录选不可变出口，缺配置、未启用或站点不符则拒绝。不从前端、URL 参数或令牌内容推断代理。用户输入不能指定代理和目标 URL。
- [ ] 修改同模块 `api.py`、`transport.py`、`oauth.py`，新增显式 `route` 参数。本土 requests 使用独立 Session、trust_env=False、显式 proxies；http.client 使用 HTTPSConnection 连接隧道内 HTTP 代理，set_tunnel 到固定 API 主机 443，验证平台证书。禁止重定向和自动重试。保留跨境现有 requests 代理与 transport 原路径。
- [ ] 在 `A/meli_accounts/store_api.py`、`A/meli_token_sync/store.py` 拦截旧 `_token()` 和无角色回退路径获取本土凭据。提供私有 `_mx_client(operation)`，仅允许已绑定且凭据可用的店铺按操作白名单读取，内部持有令牌和出口。授权、同步服务单独走受限内部接口。不能给任意旧代码一个可直连的本土 Token。
- [ ] 检索 `rg -n 'access_token|_token\(|transport.send|client.send|platform_api.request' deploy/mercado/addons`，覆盖 BFF、导入、发布、优化、计划任务和旧连接器。未迁移入口前后端均拒绝本土店。验证手工构造请求同样被拒绝，无外呼。复跑 T0，提交模型与路由。

## T3　首授权、同域回调和重新授权

- [ ] 新增 `A/meli_accounts/tests/test_local_oauth.py`。最少覆盖 `test_two_stores_reverse_callbacks`、`test_wrong_browser_or_company`、`test_expired_or_duplicate_state`、`test_concurrent_callback_exchanges_once`、`test_wrong_seller_keeps_old_binding`、`test_lost_response_no_replay`、`test_global_and_legacy_callback`。前两家店倒序返回仍各自命中。过期、错会话、换公司、重复参数、缺 state 和拒绝授权均不换码。并发相同回调最多一次 POST。先运行 T0 集成测试。
- [ ] 在授权服务器建 `account_type=local, site=MLM` 的待授权店铺，记下 **REMOTE_ID**。已有店铺复用原记录。已知卖家 ID 时预绑定期望值，未知则首次取回身份后要求管理员核对 ID 和昵称再启用导出。业务端的 **LOCAL_ID** 独立生成，两者不可互换。
- [ ] 修改 `A/meli_accounts/controllers.py` 的 `StoreAuthorization.start`。首授权从授权端店铺表单触发，已绑定店铺由工作台使用 `token_remote_id` 打开 `https://erp.yingshi.dev/meli/stores/{REMOTE_ID}/authorize`。校验当前登录用户、公司、经理权限、授权端角色和 App ID。沿用授权端 Odoo 会话。固定 Host 和 HTTPS，代理应正确传递原始 Host 和协议。
- [ ] 新增 `A/meli_accounts/oauth_attempt.py` 并在 `__init__.py` 注册。使用不可通过普通 RPC 读写的尝试记录。用 `secrets.token_urlsafe(32)` 随机值加 `store2_mx_` 前缀作为 state，库内仅存其摘要、会话随机绑定值摘要、uid、company、store、app_id、预期 seller、当前令牌版本、过期时间、阶段。有效期 900 秒。授权端使用 Odoo 内置 HMAC、会话摘要与 state 摘要派生 PKCE verifier，无需在共享会话文件中保存。不同店允许并行，同店最新尝试使先前未兑换的授权失效。
- [ ] 授权跳转使用 T0 核实的入口，参数使用标准 URL 编码一次。`code_challenge=BASE64URL(SHA256(verifier))` 去填充。浏览器只拿到 challenge。App Secret 和 verifier 不发送到浏览器。

```text
response_type=code
client_id=<本土 App ID>
redirect_uri=https://erp.yingshi.dev/meli_login
state=<一次性随机值>
code_challenge=<本次 challenge>
code_challenge_method=S256
```

- [ ] `StoreAuthorization.index` 继续使用 `GET /meli_login`、`auth='user'`。本土分支先于现有 store2 分支识别。拒绝无效本土 state，不能落到旧连接器；存在本土待处理会话时，缺失 state 的回调直接拒绝。保留已明确归属旧流程的处理。再校验会话、uid、公司、权限、店铺、类型、版本和时效。取消或平台返回 error 时结束尝试并展示无敏感信息的原因。
- [ ] 使用短独立事务原子领取 `pending → exchanging`，只处理实际更新的 1 行。与 `_refresh_source()` 共用店铺级互斥，禁止在未决轮换上覆盖新结果。提交领取后才允许网络调用。收到结果后再次检查尝试 ID、绑定与版本。回调请求或 ORM 被重试时只返回尝试状态，禁止再次发送 code。
- [ ] 授权端经 mx_01 对 `https://api.mercadolibre.com/oauth/token` 发一次表单 POST。参数为 `grant_type=authorization_code`、本土 `client_id`、`client_secret`、`code`、最初完全一致的 `redirect_uri`、`code_verifier`。校验响应类型、有效期、user_id 和双令牌。使用新 Access Token 经同一路由请求 `GET /users/me`，要求 id 与 token.user_id、预期与既有绑定相符，site_id 为 MLM，且通过 `_check_seller()`。验证失败不覆盖旧凭据，不重复换码。授权结果丢失时标记 unknown 并发起全新授权。
- [ ] 通过 `meli_accounts` 定义并由 `meli_token_sync` 覆盖的私有 `_accept_local_grant(grant, profile, attempt)` 持久化；同步模块未安装则在 start 阶段拒绝。新店一次事务写入 seller、昵称、授权时间、过期时间、双令牌、token_role=source、version=1、binding、verified_at、rotated_at、healthy，默认 token_enabled=False，管理员核对后启用。已有 source 通过现有 write 只递增一次，再写复核结果，不重新初始化。结果页 303 跳转授权端固定店铺页，不携带 code。业务端刷新同步状态，不做跨站 Cookie 传递。
- [ ] 在授权端网关、Odoo HTTP 日志、错误追踪和浏览器响应上验收。回调路径不记录查询串，不展示原始错误，不记录授权头、verifier、Token 或表单。回调返回 `Cache-Control: no-store`、`Referrer-Policy: no-referrer`。用合成标记做日志泄漏测试。复跑 T0 并提交回调实现。

## T4　刷新、导出和旧绑定兼容

- [ ] 在 `A/meli_token_sync/tests/test_sync.py` 增加 `test_global_v1_binding`、`test_local_cannot_downgrade`、`test_app_mismatch`、`test_refresh_once_after_lost_response`、`test_replica_no_refresh_secret`。运行 T0，验证 v1 跨境绑定不要求新增字段；伪装成本土或缺少身份字段均拒绝。
- [ ] 修改 `store.py::_identity`、`protocol.py::matches/verify/check_export` 和 `export.py`。分类型对比，禁止沿用所有字段均有值的通用判断。

| 身份 | 必须一致 | 规则 |
|---|---|---|
| global v1 | company_id、seller_id、marketplace_seller_id、site、logistic_type | 只允许已知跨境店使用旧绑定，维持原映射校验 |
| local v2 | schema_version=2、company_id、account_type=local、seller_id、site=MLM、oauth_app_id、egress_code=mx_01 | 不依赖虚构子卖家或固定物流类型。用 /users/me 校验，抽样用本土商品接口 |

- [ ] 导出 SQL 为上述两类分别断言数据库行与 JSON 绑定一致，跨境分支显式要求 global。保留公司 1、source、enabled、connected 等过滤。旧请求不返回本土记录。本土请求单独使用版本化封包 `{"schema_version":2,"versions":{"<REMOTE_ID>":-2}}`。修改 `protocol.pull` 和 `replica.py` 按类型拆批，禁止本土降级。-2 仅取元数据，-1 强制读取；仅对 healthy 且剩余超过 5 分钟的凭据返回 Access Token。永远不导出 Refresh Token 和 Secret。
- [ ] 修改 `refresh.py` 和 `protocol.py::exchange`。本土应用按源端 App ID 取密钥，不能继续依赖公司跨境 Secret。复用现有每 5 分钟检查、距轮换满 3 小时或剩余不足 1 小时轮换的策略。发送前持久化 pending，收到新凭据先落库再经 mx_01 复核。复核失败仅重试身份 GET。仅能证明请求未发出时才允许重试旧刷新令牌；发送后超时、进程崩溃或响应不确定时冻结该次兑换，核对版本或重新授权。
- [ ] 业务端同步前检查 remote_id、版本单调性、同版本内容、有效期和完整身份，使用业务端 mx_01 二次请求 /users/me 后保存。定时任务、手动同步及 sample 都必须使用相同路由。保留旧跨境店暂停同步的原逻辑。复跑 T0，提交兼容升级。

- [ ] 明确区分凭据可用和业务准入。关闭业务读取时只允许授权验证、刷新复核和指定管理员的单商品 sample。与旧版交错部署时 v1 只能访问跨境行，未部署 v2 时拒绝绑定本土店。

## T5　解决新店第一次绑定

- [ ] 在 `A/meli_token_sync/tests/test_sync.py` 覆盖 `test_bind_pending_local`、`test_duplicate_remote_rejected`、`test_metadata_only_before_confirm`。当前 `optimization_worker/token_sync.py` 的 bind 要求本地已 connected，无法直接完成本土新店首次绑定。保持原 bind 不变。
- [ ] 新增 `bind-local --shop-id LOCAL_ID --remote-id REMOTE_ID --expected-seller SELLER_ID`。仅接受没有凭据、没有角色且为 pending 的本土店。管理员先核对授权端显示的真实卖家 ID。用 v2 元数据 -2 检查同公司、MLM、卖家、App、出口和源端健康状态。事务锁内重查，限制同一远端不能绑定两次。写入受信身份、replica、token_remote_id、binding、waiting、token_enabled=False。为兼容现有 _bound，身份绑定后可设 connected，但 UI 必须显示“待同步”，没有健康令牌前不可调用业务 API。
- [ ] 修改 `A/meli_optimization/static/src/workbench.xml` 和 `A/meli_token_sync/replica.py::token_dashboard`，显示本土/跨境、远端编号、卖家、出口、状态和复核时间。未绑定时提示先在授权端建店，已绑定时才显示对应重新授权链接。禁止在链接中拼接本地 ID。新增授权端管理员按钮「核对卖家并启用同步」，要求填写期望的 SELLER_ID，核对本人权限、身份和 verified 状态后仅打开 token_enabled；该按钮不触发重新兑换。
- [ ] 复跑 T0，提交首次绑定与工作台。以下命令仅在试点授权成功、源端管理员启用且业务端已部署后执行。变量来自两端的实际记录，切勿使用跨境店 ID。

```bash
export PYTHONPATH=deploy/mercado
: "${LOCAL_ID:?缺少业务店铺 ID}" "${REMOTE_ID:?缺少授权店铺 ID}" "${SELLER_ID:?缺少本土卖家 ID}"
.venv/bin/python -m optimization_worker.token_sync bind-local --shop-id "$LOCAL_ID" --remote-id "$REMOTE_ID" --expected-seller "$SELLER_ID" &&
.venv/bin/python -m optimization_worker.token_sync enable --shop-id "$LOCAL_ID" &&
.venv/bin/python -m optimization_worker.token_sync check --shop-id "$LOCAL_ID" &&
.venv/bin/python -m optimization_worker.token_sync sample --shop-id "$LOCAL_ID"
```

- [ ] 验收 `comparison=matched`、`status=healthy`、版本一致、业务库 refresh_token 为空。空店 no_sample 与身份失败分开报告。等待一次自然轮换，版本恰好加一并传到业务端。

## T6　独立放开本土商品、库存与订单只读能力

- [ ] 在 `A/meli_optimization/tests/test_screening.py`、`tests/test_optimization_domain.py` 和 `A/meli_bff/tests/test_access.py` 加入以下断言，先运行 T0。对照[商品查询](https://developers.mercadolibre.com.mx/es_ar/administra-proyectos-aplicaciones/items-y-busquedas)、[订单查询](https://developers.mercadolibre.com.mx/es_mx/gestiona-ventas)与脱敏试点响应固定测试样本。

| 输入 | 预期 |
|---|---|
| 库存 15，订单 0 | 不命中 |
| 库存 16，订单 4 | 命中 |
| 库存 16，订单 5 | 不命中 |
| 同一订单同一商品两件、多行或多 SKU | 该商品计 1 单 |
| 缺页、卖家不符、库存口径不明 | 标为不完整或拒绝，禁止填 0 |
| 本土商品无 CBT 母商品 | 仍能读取，不调用跨境接口 |
| 直接调用标题或图片发布 RPC | 拒绝，平台写入请求数为 0 |

- [ ] 新增 `A/meli_platform_adapter/local_mx.py`。实现 `list_items(cursor)`、`get_item(item_id)`、`paid_orders(start, end)`，限制目标和操作。使用 `/users/{seller_id}/items/search`、`/items/{MLM_ID}`、`/orders/search?seller=...&order.status=paid&order.date_created.from=...&order.date_created.to=...`。需要补明细时使用 `/orders/{id}`。校验商品、卖家、站点和订单行。用真实本土响应确定分页、时间边界、变体和 Full 库存口径，不能套用 CBT 分组响应。
- [ ] 修改 `A/meli_optimization/models/screening.py`、`domain/screening.py`、`domain/screening_resume.py`、`models/screening_results.py` 和 `models/effect_sources.py`。本土店共用按商品去重的 paid 订单 ID 集合。冻结查询截止时间，用 UTC 的 [end−7 天, end) 做二次过滤。单独标明订单数和件数，不能把订单数塞进 quantity 或改变旧批次含义。断点包含公司、店铺、类型、卖家、统计口径和时间窗。未知数据不进入低订单列表。
- [ ] 修改 `A/meli_bff/service.py`、`A/meli_platform_adapter/mapping.py` 和 `registry/builtin.py`，按授权店铺选择本土只读操作。OpenClaw 只提交受权店铺 ID 和条件，禁止传入路径、出口、卖家或 Token 覆盖值。检查 `models/snapshot_gallery.py` 等仍依赖 CBT 的路径，尚未适配时只输出待优化列表并明确禁止后续发布。复跑 T0，提交只读支持。
- [ ] 下一版独立验证本土商品快照、传统变体与 [User Products](https://developers.mercadolibre.com.mx/user-products) 的影响范围。标题、图片变更须分别实现预检、人工确认、写入和回读。活动、广告和物流按接口另行验收。

## T7　上线、验收与回滚

| 顺序 | 操作 | 继续条件 |
|---|---|---|
| 1 | 固定提交，记录两端旧版本、配置、SSH 导出脚本路径与校验值。备份两端数据库和相关配置，记录四家老店角色、绑定、版本及一条只读样本 | T0 两组测试无失败，备份可恢复 |
| 2 | 部署 T1 并验证双端来源和断网。新功能开关仍关闭 | 本土链路不可直连，老店不受影响 |
| 3 | 先部署兼容 v1/v2 的授权端与真实 SSH 导出脚本，再部署业务端。分别使用各自受管 Odoo 服务、虚拟环境和数据库配置，在维护窗口升级已安装的相关模块并重启 | 旧店 token_sync check、抽样商品和工作台正常，旧回调保留 |
| 4 | 仅对一对试点店启用本土授权，保持只读业务开关关闭。按 T3 首授权，T5 绑定 | 复核两端版本和卖家，确认业务端没有刷新令牌 |
| 5 | 观察一次正常续期及同步，再启用试点读取。断开试点出口做故障演练，恢复后重查 | 无直连，无重复兑换，老店可用 |
| 6 | 按库存 > 15 且近 7 天已付款订单 < 5 生成试点清单。抽查边界商品、订单 ID 和空数据 | 页面、OpenClaw、手工按订单 ID 核对一致，发布次数为 0 |

- [ ] 新增表和字段需要升级模块。下列模板仅用于已核验的维护环境，先停对应 Web 和调度并确认无在途兑换。授权端建议升级 `meli_platform_adapter,meli_accounts,meli_token_sync`，业务端另加 `meli_bff,meli_optimization`。只对已安装模块用 -u，缺依赖先在预演库安装验证。不要在两台服务器共用同一份配置文件。

```bash
"${ODOO_PYTHON:?}" "${ODOO_BIN:?}" -c "${ODOO_CONF:?}" -d "${ODOO_DB:?}" \
  --no-http --max-cron-threads=0 --stop-after-init -u "${UPGRADE_MODULES:?}"
```

- [ ] 记录脱敏的 request_id、节点、店铺、操作、出口编码、状态码、耗时和版本。确认授权与刷新服务、业务 Web、launchd 同步进程均读到自己的配置；shell 测试通过不能代替真实进程验证。
- [ ] 任一本土直连、身份混用、旧店失败、凭据进入日志或未知兑换均立即停止扩大范围。先关闭业务读取和本土客户端，再暂停试点同步及授权端新兑换，保留旧店刷新。检查进行中的请求，禁止切换成默认出口。仅暂停同步无法阻止已缓存的令牌继续使用。
- [ ] 回退时优先保留能识别 local 的兼容版本和禁用开关。回退至旧代码前必须先隔离本土记录，防止旧程序将其当跨境店使用。保留新版本号与最新凭据，不把旧 Refresh Token 或旧数据库备份直接覆盖到已轮换的线上授权。恢复后先核对身份与版本，再恢复同步和只读业务。

## 完成记录

每次验收填写提交号、两端实际模块版本、试点 LOCAL_ID/REMOTE_ID、双端出口、回调结果、首次及续期后的凭据版本、旧店回归、断网结果、只读筛选结果和回滚演练结果。不能把尚未执行的联调标记为已通过。

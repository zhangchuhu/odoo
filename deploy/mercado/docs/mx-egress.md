# 墨西哥本土店接入与试点核对

当前为代码及离线验证版本。没有部署、改动公网、登录卖家或生成真实店铺数据。两项本土开关默认均关闭。跨境店仍使用原应用和 v1 同步。分支基线为本地 19.0 的 `cccc9eaca`。授权端先前只读核对的版本为 `43de315b51c0`，发布前需重新比对实际插件目录、定时任务和 SSH 强制命令。不要直接将整个业务仓库覆盖到授权端。

## 拓扑与前置条件

用户确认授权服务器和预期公网出口均为 `43.130.111.198`，别名 `cvmmx`。这个地址是配置目标，实际公网来源、所在区域、运营商 NAT 和固定地址保障尚未验证。

| 服务 | 内网路径 | 用途 |
|---|---|---|
| erp.yingshi.dev | 本机访问 10.88.0.1:3128 | 接受浏览器回调、换码、轮换、复核、SSH 只读导出 |
| rongzhi.site | 10.88.0.3 经 WireGuard 到 10.88.0.1:3128 | 同步后复核与试点读取 |
| Squid | 仅监听 10.88.0.1:3128 | 只准 CONNECT 到 api.mercadolibre.com:443，保持端到端 TLS |

浏览器登录和回调走用户浏览器。SSH 同步与其他店铺不改默认网关。若要求登录本身也来自墨西哥，操作人员需使用当地受控浏览器。授权端与出口同机，一台机器故障会同时影响本土授权和读取。不要为此配置直连回退。

## 配置模板

文件在 [scripts/mx-egress](../scripts/mx-egress/)。以下仅用于后续已获授权的部署。先确认 Linux 发行版、systemd、Squid 版本和服务用户、WireGuard 支持、网卡、IPv4、路由、网段冲突与防火墙。模板假定 /usr/sbin/squid 和 proxy 用户。不要启动发行版自带的公共默认监听器。预先封禁公网 TCP 3128，仅允许必要的 WireGuard UDP 51820，其他现有服务规则不动。

1. 两端分别在受保护目录生成 WireGuard 密钥，只交换公钥。把 server.conf.in 和 replica.conf.in 在各自机器渲染为仅管理员可读的 wg-mx.conf。Linux 使用 /etc/wireguard/wg-mx.conf 和 wg-quick@wg-mx，Mac 使用受管 WireGuard 配置。业务端只路由 10.88.0.1/32。服务端只接受该对端的 10.88.0.3/32。无需开启 IP 转发。主机防火墙只允许 lo 和 wg-mx 的授权来源访问监听端口，业务端限制该目的地址只能走隧道。验证停隧道后不会经其他路由抵达同名内网地址。
2. 明确绑定独占 IPv4 或固定 SNAT，禁止代理进程使用备用公网地址和 IPv6。将 squid.conf.in 中的占位符换成出口网卡实际本地 IPv4，保存为 /etc/mx-egress/squid.conf。NAT 环境不能把未绑定到网卡的公网地址填进此处。使用 `squid -k parse -f /etc/mx-egress/squid.conf` 和实际版本核验。确认日志和 TLS 解密均关闭，DNS 可信，配置及脚本仅管理员可修改。
3. 把 guard.py 放入 /usr/local/lib/mx-egress/，将 mx-egress.service 放入 /etc/systemd/system/。在 /etc/mx-egress/probe.env 配置 `MX_ECHO_HOST` 为自有 HTTPS 主机名。该主机的 /ip 必须在 TLS 下直接返回 TCP 对端 IPv4 纯文本，不采信转发头、不缓存、不重定向。守护程序使用与 Squid 一致的源地址，启动前核验，运行中每隔 8 秒再探测。地址不符、超时、无效响应将停止代理，阻塞由 systemd 看门狗兜底。探测有间隔，不能替代固定 SNAT 与防火墙。使用 `systemd-analyze verify /etc/systemd/system/mx-egress.service` 验证模板，确认目标系统支持并执行 IPv6 限制。
4. 在无凭据预演环境启动服务。先核验 `wg show`、`ss -lnt`、两端默认路由、公网 3128 拒绝。临时只增加自有回显主机的精确 CONNECT 例外，双端经同一个代理核验返回 43.130.111.198。记录时间和 IP，删除例外并确认同一请求被拒绝。再运行下方命令，要求 CONNECT 200、TLS 0 并收到平台响应。401 或 403 只证明网络可达。断隧道、禁代理、模拟回显变更和回显停服均须关闭相应通路。先恢复测试配置，再开启本土应用。

```sh
curl --noproxy '' --proxy http://10.88.0.1:3128 --connect-timeout 8 --max-time 20 \
  --silent --show-error --output /dev/null \
  --write-out 'CONNECT=%{http_connect} HTTP=%{http_code} TLS=%{ssl_verify_result}\n' \
  https://api.mercadolibre.com/users/me
```

## 节点环境和试点

| 变量 | 授权服务及刷新进程 | 业务服务、同步进程及筛选 Worker |
|---|---|---|
| MELI_NODE_ROLE | source | replica |
| MELI_MX_CLIENT_ID | 本土应用数字 ID | 同一个公开 ID |
| MELI_MX_CLIENT_SECRET | 仅受管密钥注入 | 禁止配置 |
| MELI_MX_ENABLED | 预演通过后设置 1 | 预演通过后设置 1 |
| MELI_MX_PILOT_STORE_IDS | 唯一授权端记录 ID | 唯一业务端记录 ID |
| MELI_MX_PROXY_URL | http://10.88.0.1:3128 | http://10.88.0.1:3128 |
| MELI_MX_READ_ENABLED | 保持关闭 | 自然轮换验收后才设置 1 |

SSH 强制命令使用受管包装脚本给 export.py 单独注入 source 角色、应用 ID、本土开关及授权端试点编号。禁止从客户端接收配置，禁止把 Client Secret 或令牌写入命令行、日志或仓库。SSH 侧仅用现有受限导出密钥，检查实际 Python 路径、数据库和授权端用户是否满足 export.py 的连接设置。业务端参考[原同步说明](store-token-sync.md)。更新系统服务时也要更新独立 cron、launchd 与命令行执行环境。

1. 预演升级已安装模块并验证四家跨境店，参见[实施计划 T7](../../../docs/superpowers/plans/2026-12-28-local-mx-oauth.md)。本土应用需登记精确回调 `https://erp.yingshi.dev/meli_login`，启用 S256，确认开发者后台允许本土卖家和所需读取权限，实测 `https://auth.mercadolibre.com.mx/authorization`。网关必须固定受信 Host、HTTPS 和数据库，禁止记录回调查询串、Location、请求体、Authorization、Cookie 和响应体。检查网关、错误追踪和 Odoo 均不含合成标记。
2. 配置公开应用 ID 后，由管理员在公司 1 两端各新建一条 MLM 墨西哥本土店，分别记下记录 ID。保持原有跨境配置不变。填入各自的试点编号，开启本土授权，保持业务读取关闭。由已登录授权端的管理员点击授权，在同一浏览器确认卖家。回调只接受当前公司和一次性授权，15 分钟过期。失效回调必须重新开始。旧连接器成功回调现在返回 Odoo 页面，不展示原始凭据。
3. 核对平台真实卖家 ID，在授权端填写并启用同步。业务端在受管配置下执行以下命令。首次绑定只读元数据，启用时才同步访问令牌。任何核对失败都要停止，禁止按店名绑定或把刷新令牌复制给业务端。

```sh
export PYTHONPATH=deploy/mercado
: "${LOCAL_ID:?}" "${REMOTE_ID:?}" "${SELLER_ID:?}"
.venv/bin/python -m optimization_worker.token_sync bind-local --shop-id "$LOCAL_ID" --remote-id "$REMOTE_ID" --expected-seller "$SELLER_ID" &&
.venv/bin/python -m optimization_worker.token_sync enable --shop-id "$LOCAL_ID" &&
.venv/bin/python -m optimization_worker.token_sync check --shop-id "$LOCAL_ID" &&
.venv/bin/python -m optimization_worker.token_sync sample --shop-id "$LOCAL_ID"
```

4. 要求 matched、healthy、业务端无刷新令牌，观察一次自然轮换后版本一致，再给业务端打开读取。需要工作台批量筛选时核实 `meli_optimization.store_scope_v2` 和 `meli_optimization.bulk_screening` 的原有配置。OpenClaw 使用 optimization_screen_preview，提交业务端 shop_id、稳定 request_key 及 `{"site_id":"MLM","stock_min":16,"orders_max":4}`。用返回的 preview_id（预览返回字段 id）和 digest 调用 optimization_screen_execute，运行中复用同一参数。界面和 OpenClaw 均应只保存待优化清单，不创建优化记录或发布任务。
5. 按商品统计连续 168 小时内创建的 paid 订单，UTC 左闭右开，按订单 ID 去重，销售件数另列。库存取卖家刊登 available_quantity，有变体时核对变体总和。抽查 Full 库存、无变体、User Products 和订单分页。首版商品或扩展时间窗原始订单超过 1000 条会拒绝生成部分结果。库存未知单独排除，订单证据不完整时整批停止。

发现异常先关闭业务端读取并暂停该店同步，保留凭据版本和审计。网络异常时关闭本土开关，保留跨境配置。换码或刷新响应不明时禁止重复兑换，参见[中断恢复](../addons/meli_token_sync/README.md)。已经轮换后不能恢复旧令牌。若需回退代码，先停本土任务并确认旧版本不会处理本土记录。

## 隔离验证

仓库根目录执行。Odoo 脚本使用临时数据库、隔离数据目录与本机测试端口。样本均为合成数据，不涉及真实凭据。出口测试验证模板约束和模拟探针，不会在 Mac 上安装或启动 Squid。

```sh
.venv/bin/python deploy/mercado/tests/run_unit.py
.venv/bin/python deploy/mercado/tests/run_optimization_odoo.py --http --mx-auth
.venv/bin/python deploy/mercado/tests/run_optimization_odoo.py --mx-browser
.venv/bin/python deploy/mercado/scripts/mx-egress/test_guard.py
(cd deploy/mercado/mcp && npm test)
```

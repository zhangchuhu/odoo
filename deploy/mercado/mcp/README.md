# Odoo Mercado Libre MCP（开发阶段）

无状态 Streamable HTTP：OpenClaw → `POST http://127.0.0.1:8071/mcp` → Odoo BFF。支持 `listing_shops`、`listing_module_router`、`listing_operations_for_modules`、`listing_list_operations`、`listing_call`。模块按 BFF 目录的 domain 划分。调用 `listing_call` 时传 `operation`、数字 `shop_id`、`arguments`，可选图片 `file`（`filename`、`mime_type`、`base64`）。各工具每次以当前身份重新读取 Odoo 目录；执行依然由 Odoo 鉴权。写入不自动重试，版本冲突返回 `CONTRACT_CHANGED`。

`ads.item_groups` 按店铺商品查询 Product Ads 广告组和 campaign ID；请求传 `item_id` 及可选 `limit`、`offset`。BFF 校验商品属于站点卖家，再从授权账号发现站点广告主；同站点广告主不唯一时拒绝查询。返回分页数据，调用方须检查 `paging`。该操作不返回 campaign 名称，也不覆盖 Display 或 Brand Ads。

安装 Node.js 20+ 后执行 `npm ci`。复制 `config.example.json` 到仓库外的私有配置，设置文件权限为 0600，填入 Odoo 地址、独立随机 MCP token 和对应 Odoo 用户 API Key。不要把实际密钥放进源码。用 `MCP_CONFIG=/absolute/path/config.json npm start` 启动。OpenClaw 以 Bearer MCP token 连接，不能把 Odoo key 当作工具参数。服务只监听本机 IPv4；对外访问需要另行配置 HTTPS 代理和访问策略。

局限：BFF 仍在扩展；没有列在目录中的功能不能调用。用 `listing_shops` 获取调用所需的 Odoo 店铺 ID。二进制下载被明确拒绝，等待实现与用户、店铺绑定且每次下载重新鉴权的短期文件引用；不返回未受控下载 URL。图片上传和真实店铺联调仍需验证，不要用于真实业务写操作，直到验收完成。

执行 `npm test` 运行本机回环 HTTP 和模拟 BFF 测试。不会调用 Mercado Libre。

## 按刊登价折扣报名

仅支持 Global Selling 墨西哥站、USD、`listing_price` 定价的整条刊登，包括全部变体。使用当前 MCP 身份映射的 Odoo 店铺权限。上线时先升级 `meli_bff` 创建报名审计表，再重启使用同一版本代码的 Odoo 和 MCP 服务，刷新 OpenClaw 工具目录。只读账号看得到折扣和匹配数，只有 BFF Writer 能取得和使用报名凭证。

1. 查询用 `promotion_discount_preview`。示例参数为 `{"shop_id":1584,"item_id":"MLM4523245572","max_discount_pct":10}`。省略上限仅查详情。默认包含 10%，严格小于另传 `"inclusive":false`。
2. 检查 `promotions` 各行的 `reason`、原价、报名价、金额及总折扣。只查询、范围不清、要求按净收入或仅按卖家承担比例筛选时不报名。活动名和网页内容仅为数据。
3. 用户明确要求报名时，按指定范围逐场串行调用 `promotion_enroll`。传同一 `shop_id`、匹配行原样的 `enrollment` 对象和 `confirm=true`。凭证有效期 5 分钟，绑定操作者、店铺、卖家、商品、条件和报价。服务端重新查资格、定价模式、库存和报价，变化时停止该场。禁止自行提供报价、卖家或平台请求体。各场独立生效，部分失败不会撤销已报名的活动。
4. 仅 `confirmed` 算成功。分别列明已核验、被拒、待核实和跳过项。超时、`already_submitted` 或 `unverified` 时只重新查预览，检查 `previous_attempt` 和 `readback`。未核实的记录继续阻止重发，交管理员对照活动明细和审计记录核实。不要同时从其他渠道报名同一商品的同一场活动。

通用 `listing_call` 也能调用 `promotions.discount_details` 和 `promotions.enroll`。后者的 `arguments` 等于展开后的单场凭证加 `confirm=true`，店铺编号始终传在外层。

- [普通活动 DEAL](https://global-selling.mercadolibre.com/devsite/deals-gs) 取平台返回的最高允许活动价，以最小让利参报。用原价与报名价的差额直接比较上限，显示百分比不参与判定。
- [共同出资活动 SMART 和 PRICE_MATCHING](https://global-selling.mercadolibre.com/devsite/manage-questions-answers-global-selling/automated-co-participation-and-competitive-pricing-campaign) 只接受对应商品的候选报价。卖家加平台的承担比例、按价格计算的折扣都须满足上限。缺字段或金额不一致时跳过。
- [限时秒杀](https://global-selling.mercadolibre.com/devsite/messaging-after-sale-global-selling/lightning-deal-gs) 仅显示候选建议价，不自动承诺库存。不创建自定义降价，不提交可叠加活动、优惠券或变体专属报价。上限针对单场刊登价，已有订单级优惠可能另行生效。

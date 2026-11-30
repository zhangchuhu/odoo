# 活动与广告能力矩阵（2026-12-01）

本次连接器仅暴露文档搜索和读取，无店铺查询工具，当前进程也无店铺凭证环境变量。以下所有动作的**本次真实响应字段均未核验**。注册表核验日期为历史元数据；官方示例、测试样本和字段名都不能证明当前店铺有权限。实时 GET 成功且通过身份校验后才可展示数据。

|动作与官方依据|授权、身份与粒度|分页、回读和可用范围|
|---|---|---|
|查询已有广告组 [Product Ads](https://global-selling.mercadolibre.com/devsite/en_us/new-product-ads)|复用 ads.item_groups，shop/read、item ownership，后端解析 advertiser。站点 listing，非 CBT 或颜色。|按 limit≤50、offset≤9950 读取，超过覆盖范围标记不完整。结果只证明已有归属。|
|读取每日广告 [Product Ads](https://global-selling.mercadolibre.com/devsite/en_us/new-product-ads)|仅可在下述身份条件满足后使用受控入口。必须唯一 ITEM 组、external ID 匹配，明细的 item、group、campaign、advertiser 全部对应；共享组不可归因。|日期过滤，翻完组及明细页后 GET campaign 核对 ID。取 prints、clicks、cost、direct_amount、total_amount、direct_units_quantity。缺值保留未知；当前预算和 ROAS 目标仅代表观察时点。|
|列可加入广告组 / 加入 [Product Ads](https://global-selling.mercadolibre.com/devsite/en_us/new-product-ads)|官方描述新增、移动和更新广告，尚无已核实的店铺目标组枚举、目标归属、资格及新增与移动区分。|目标列表分页未验证。禁止提交；未来须回读该商品实际所属组，检查旧归属和新归属，不能以成功响应认定生效。|
|店铺活动列表 [Manage Promotions](https://global-selling.mercadolibre.com/devsite/en_us/manage-promotions-gs)|promotions.seller_list，shop/read、shop ownership；使用本地 child seller，活动存在只能证明店铺活动范围。|注册输入无分页参数，出现未读后页须标记部分。活动状态和日期不能证明商品报名。|
|候选及参与状态 [Manage Promotions](https://global-selling.mercadolibre.com/devsite/en_us/manage-promotions-gs)|promotions.item_candidates，shop/read、item ownership。按站点商品和 child seller 查询，candidate 资源示例有 item_id、promotion_id、type、status.id。|注册输入仅 item_id；分页或列表完整性未知时不可断言无活动。逐活动回读参与状态、offer 与 listing 身份，未知枚举保留未知。|
|活动报名、价格、折扣 [Manage Promotions](https://global-selling.mercadolibre.com/devsite/en_us/manage-promotions-gs) · [Seller Campaign](https://global-selling.mercadolibre.com/devsite/manage-sales-global-selling/seller-campaign)|DEAL、LIGHTNING、SELLER_CAMPAIGN、PRICE_DISCOUNT 允许卖家定价；DOD、MARKETPLACE_CAMPAIGN、PRE_NEGOTIATED 接受平台条件。LIGHTNING 有库存要求。每项均需验证候选、截止时间和该卖家 pricing_model（listing_price 或 net_proceeds）。|当前禁用所有报名。尚无店铺实测的价格币种、上下界、折扣输入格式、有效报价与回读；其他活动类型亦禁用。回读须匹配 listing、活动及 offer 并识别待审核状态。|

variant_workbench 的公司、店铺、站点商品与成员快照用于定位工作台记录，任何颜色或尺码成员都不能单独证明平台广告或活动仅影响该变体。服务端先做用户公司、店铺及记录访问检查，再通过受控的 shop/item 策略读数据。CBT 父商品必须先取得经店铺验证的站点映射。

七日取站点昨日向前七个完整自然日。代码 SITE_ZONES 映射 MLM Mexico_City、MLB Sao_Paulo、MLC Santiago、MCO Bogota、MPE Lima（均在 America/ 下）；平台报表日边界尚未实测。不同币种不合并，缺日或零分母隐藏派生比率。401/403 显示授权不可用，404 显示资源无法确认，429 遵守 Retry-After，超时及 5xx 标记失败并保留带时间的旧快照。返回空页仅在分页完整、身份明确时代表空结果。

## 逐动作接口核对

下表记录代码发出的请求。字段为实现读取或要求的字段；本次所有行均无现场样本。广告接口依据上表 Product Ads，活动接口依据 Manage Promotions 及类型专页。A 表示 /marketplace/advertising/{site}/product_ads，P 表示 /marketplace/seller-promotions。

|动作|方法、路径、版本|字段或判定|当前资格|
|---|---|---|---|
|站点商品归属|GET /marketplace/items/{item_id}，未设版本头|id、site_id、seller_id 与所选店铺及商品一致|可受控查询|
|解析广告主|GET /advertising/advertisers，api-version 1，product_id=PADS|advertisers 中 site_id 唯一匹配且 advertiser_id 为有效正整数|可受控查询|
|查询商品现有组|GET /marketplace/advertising/{site}/advertisers/{advertiser}/product_ads/ad_groups/search，api-version 2|filters[item_ids]；id、ad_group_type、ad_group_external_id、date_created、campaign_id、advertiser_id|可受控查询，注册表 offset≤9950；效果来源另限 total≤1000|
|广告日明细|GET A/ad_groups/{group}/ads，api-version 2|请求 date_from=date_to、filters[item_ids] 和 metrics；源码读取分页 paging 及 results 行的 item_id、ad_group_id、advertiser_id、campaign_id 以核对身份，读取 metrics 内上表六项指标。行 currency_id 缺失时取计划币种或传入币种；行 status 仅作为昨日采集时观察到的当前状态。字段来源已由源码确认，当前店铺返回情况未知|仅可在验证归属及标识后采用|
|广告计划回读|GET A/campaigns/{campaign}，api-version 2|id、currency_id、budget、roas_target；配置仅作当前观察|仅在计划归属链完整时采用|
|列可选广告组|本店适用方法、路径、版本未核实|可加入资格、完整分页未知|禁用|
|加入广告组|本店适用方法、路径、版本未核实|新增与迁移语义、目标资格及回读未知|禁用|
|列店铺活动|GET P/users/{child_seller}，version v2|店铺活动 id、type、status 等仅有文档证据|可受控查询|
|查商品活动|GET P/items/{site_item}?user_id={child_seller}，version v2|候选通知资源和此列表形状须分别验证；商品报名字段尚无现场证据|可受控查询；保留未识别状态|
|报名|SELLER_CAMPAIGN 文档示例 POST P/items/{site_item}；各类型及版本的本店适用性未知|资格、输入、价格模型和回读未知|禁用|
|填写活动价格|随活动报名，各类型请求字段、版本尚未核实|报价币种、净收益与挂牌价及活动上下界未核实|禁用|
|填写活动折扣|各类型请求路径、版本、字段及单位尚未核实|百分比建议不能证明可直接提交百分比|禁用|

效果来源入口 fetch_day 首先校验站点格式，再以 _item 验证店铺卖家、商品和站点。read_item_daily_ads 本身不能承担调用者权限或整条身份链校验。读取每页要求 total 为稳定整数且 ≤1000、offset 连续、页长 ≤50；超过上限或未读完返回 pagination_incomplete。read_product_ads 自身也核对 item/site/child seller，并要求每条组记录的 advertiser_id 匹配已解析广告主；读日明细再核对行与组身份，campaign_id 缺失会被 isdecimal() 拒绝。该调用链可以复用平台归属校验，但直接调用来源函数会绕过工作台用户、公司及店铺记录的访问检查。工作台须先完成 Odoo 记录权限校验，再以已授权店铺和商品调用，处理来源异常。无法验证时显示不可用。

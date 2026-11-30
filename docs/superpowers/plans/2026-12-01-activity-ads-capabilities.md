# 活动与广告能力矩阵（2026-12-01）

本次连接器仅暴露文档搜索和读取，无店铺查询工具，当前进程也无店铺凭证环境变量。以下所有动作的**本次真实响应字段均未核验**。注册表核验日期为历史元数据；官方示例、测试样本和字段名都不能证明当前店铺有权限。实时 GET 成功且通过身份校验后才可展示数据。

|动作与官方依据|授权、身份与粒度|分页、回读和可用范围|
|---|---|---|
|查询已有广告组 [Product Ads](https://global-selling.mercadolibre.com/devsite/en_us/new-product-ads)|复用 ads.item_groups，shop/read、item ownership，后端解析 advertiser。站点 listing，非 CBT 或颜色。|按 limit≤50、offset≤9950 读取，超过覆盖范围标记不完整。结果只证明已有归属。|
|读取每日广告 [Product Ads](https://global-selling.mercadolibre.com/devsite/en_us/new-product-ads)|复用 effect_sources.read_item_daily_ads。必须唯一 ITEM 组、external ID 匹配，明细的 item、group、campaign、advertiser 全部对应；共享组不可归因。|日期过滤，翻完组及明细页后 GET campaign 核对 ID。取 prints、clicks、cost、direct_amount、total_amount、direct_units_quantity。缺值保留未知；当前预算和 ROAS 目标仅代表观察时点。|
|列可加入广告组 / 加入 [Product Ads](https://global-selling.mercadolibre.com/devsite/en_us/new-product-ads)|官方描述新增、移动和更新广告，尚无已核实的店铺目标组枚举、目标归属、资格及新增与移动区分。|目标列表分页未验证。禁止提交；未来须回读该商品实际所属组，检查旧归属和新归属，不能以成功响应认定生效。|
|店铺活动列表 [Manage Promotions](https://global-selling.mercadolibre.com/devsite/en_us/manage-promotions-gs)|promotions.seller_list，shop/read、shop ownership；使用本地 child seller，活动存在只能证明店铺活动范围。|注册输入无分页参数，出现未读后页须标记部分。活动状态和日期不能证明商品报名。|
|候选及参与状态 [Manage Promotions](https://global-selling.mercadolibre.com/devsite/en_us/manage-promotions-gs)|promotions.item_candidates，shop/read、item ownership。按站点商品和 child seller 查询，candidate 资源示例有 item_id、promotion_id、type、status.id。|注册输入仅 item_id；分页或列表完整性未知时不可断言无活动。逐活动回读参与状态、offer 与 listing 身份，未知枚举保留未知。|
|活动报名、价格、折扣 [Manage Promotions](https://global-selling.mercadolibre.com/devsite/en_us/manage-promotions-gs) · [Seller Campaign](https://global-selling.mercadolibre.com/devsite/manage-sales-global-selling/seller-campaign)|DEAL、LIGHTNING、SELLER_CAMPAIGN、PRICE_DISCOUNT 允许卖家定价；DOD、MARKETPLACE_CAMPAIGN、PRE_NEGOTIATED 接受平台条件。LIGHTNING 有库存要求。每项均需验证候选、截止时间和该卖家 pricing_model（listing_price 或 net_proceeds）。|当前禁用所有报名。尚无店铺实测的价格币种、上下界、折扣输入格式、有效报价与回读；其他活动类型亦禁用。回读须匹配 listing、活动及 offer 并识别待审核状态。|

variant_workbench 的公司、店铺、站点商品与成员快照用于定位工作台记录，任何颜色或尺码成员都不能单独证明平台广告或活动仅影响该变体。服务端先做用户公司、店铺及记录访问检查，再通过受控的 shop/item 策略读数据。CBT 父商品必须先取得经店铺验证的站点映射。

七日取站点昨日向前七个完整自然日。代码 SITE_ZONES 映射 MLM Mexico_City、MLB Sao_Paulo、MLC Santiago、MCO Bogota、MPE Lima（均在 America/ 下）；平台报表日边界尚未实测。不同币种不合并，缺日或零分母隐藏派生比率。401/403 显示授权不可用，404 显示资源无法确认，429 遵守 Retry-After，超时及 5xx 标记失败并保留带时间的旧快照。返回空页仅在分页完整、身份明确时代表空结果。

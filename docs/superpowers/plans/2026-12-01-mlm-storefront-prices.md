# 墨西哥商品优化列表双价格实施计划

> 实施可使用 subagent-driven-development 或 executing-plans，按下列检查项验收。

**目标**　在列表和详情展示①跨境刊登价折合 MXN、②普通墨西哥买家在售商品页的当前 MXN 售价，运营可单件或按当前页同步。

**架构与技术**　Odoo 19 平台读取适配器取得价格证据，独立 Odoo 模型保存每种价格最近一次成功值，OWL 工作台复用同一价格摘要。沿用店铺授权、公司权限及现有测试体系。

**需求依据**　本次会话已确认的两处价格标注及商品优化列表、详情截图。第一期支持 MLM，按需读取。同步只更新本地观察值。

## 已核对的样本与边界

店铺 1584 的站点刊登 MLM3217579293 返回 original_price 35.80 USD、price 34.01 USD；同轮 USD→MXN 汇率为 19.7268。后台示意图显示 16.90 和 16.05 USD，图片未提供可核对的商品 ID，不能混作同款样本。普通站点 sale_price 先前返回 403，该商品的跨境价格参考接口本轮返回 404。两个 USD 字段的业务标签需要通过同一商品同期后台验证。营业中促销、无促销、折扣到期、同款不同颜色、跨店同商品是优先复查情形。

## 任务一　确定价格来源

- [ ] 用只读请求取得同一站点商品与当前有效促销，同时记录店铺、MLM ID、卖家、变体、观测时间和币种。选一件有活动、一件无活动，同期对照卖家后台①和②以及普通买家页面主报价。验明 original_price 是否对应①；空值时仅在验证该场景后使用 price。若存在多种价格模式，分别建立对应样本。
- [ ] 换算按平台 USD→MXN 的 ratio，Decimal 计算后四舍五入保留两位。每轮批量同步共用同一汇率并保存方向、值、读取时间，原币为 MXN 则直接保存。汇率缺失时保存有效原价并标明换算待更新。
- [ ] 对买家价先测有权访问且返回 MXN 的定价接口，对照页面后接入。如无法取得，使用本店商品可信链接按普通买家环境读取墨西哥站主报价，核对卖家、刊登 ID、变体和币种。仅接受可唯一归属的商品现价，忽略划线价、分期额、单独领券价、会员价、运费和推荐商品。限定官方站点和跳转域名；遇到登录、验证、多个卖家报价或区间价无法确定时返回具体原因。没有可重复验证的读取途径时，买家价功能标为部分交付。
- [ ] 把去标识的字段样例和页面证据做成固定测试输入；两种来源均可独立成功。官方参考：[Pricing Reference](https://global-selling.mercadolibre.com/devsite/en_us/deals-gs/pricing-reference)、[Price Discount](https://global-selling.mercadolibre.com/devsite/api-docs/price-discount)。

## 任务二　实现读取、保存及权限

- [ ] 以部署版本为基线；在 deploy/mercado/addons/meli_optimization 下新增 models/product_prices.py 并在 models/__init__.py 注册。复用 models/activity_ads.py、activity_operations.py 所用的店铺与站点刊登解析和授权读取。列表输出接入 models/workbench.py 及适用的 models/variant_workbench.py。
- [ ] 为每种来源按公司、店铺、站点、站点刊登 ID、价格类型与明确的适用范围建立唯一键；商品级与变体级分开保存，商品级共用时显示“整条商品”。新模型加入 security/ir.model.access.csv 与 security/security.xml 的公司规则。
- [ ] 分别保存原币金额、币种、MXN 金额、汇率和观测时间、最近成功时间、最近尝试时间和错误原因。仅保留业务证据，不存凭证或整页。失败保留旧观测并带时间；新原价遇上汇率失败时避免组合新原价与旧折算额。
- [ ] 提供 workbench_sync_product_prices(case_ids) 与价格摘要。服务端按有权限的 case 解析真实店铺及商品，不接受客户端传入凭证、URL 或卖家身份。批量按当前页可见项去重，分别提交成功项，429 按 Retry-After 有界重试，403 不反复请求。并发写按观察时间更新，旧响应不能覆盖新值。
- [ ] 列表和详情纯读本地值；手动同步保留原图和快照版本、历史任务及营销活动状态。平台调用全部只读。

## 任务三　工作台交互

- [ ] 在 static/src/workbench.xml 与 workbench.js 接入列表“价格”列，显示“刊登价 ≈ MXN …（USD …）”及“买家价 MXN …”。详情加“同步价格”及两种价格的来源、范围、成功时间、汇率。需要时在 workbench.scss 微调列宽。
- [ ] “同步本页价格”仅处理点击时当前筛选页，分小批刷新可见行，显示完成、部分成功、失败商品数。详情仅处理当前商品。加载时防连点，切页后过期响应不得改写新页。未同步、暂未取得、上次成功价、授权失效的文案分别可识别。

## 任务四　验证及上线

- [ ] 后端先添加失败测试，再实现并通过。覆盖有/无促销、恢复原价、不同币种、半分舍入、无汇率、双来源部分失败、未知变体、跨店权限、并发乱序和原快照版本不变。测试放在插件 tests/test_product_prices.py，并从 tests/__init__.py 导入。
- [ ] 在 deploy/mercado/tests/test_workbench_actions.mjs 和插件 tests/test_workbench_browser.py 覆盖列表、详情、翻页后返回、单件及本页同步、历史价标记和权限。用 node --test deploy/mercado/tests/test_workbench_actions.mjs 及独立测试库 Odoo --test-tags /meli_optimization 运行。
- [ ] 开发区提交并推送开发分支，部署目录快进拉取，升级 meli_optimization 并重启。真实验收记录同款后台①、所用汇率和折算结果、商品页普通买家的 MXN 现价与时间，再核对列表和详情。用有促销和无促销商品各验证一次。两项成功后再合并主分支；回退以恢复上个应用版本和关闭同步入口为先。

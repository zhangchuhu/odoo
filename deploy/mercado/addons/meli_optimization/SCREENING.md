Automatic screening uses three OpenClaw MCP tools:

1. `optimization_screen_preview(shop_id, request_key, criteria)` returns immutable parsed conditions and a digest. OpenClaw displays these conditions before execution. It must ask for missing numeric thresholds rather than inventing what “low” or “high” means.
2. `optimization_screen_execute(preview_id, digest)` collects complete observations and saves matching own-shop products into one optimization batch automatically. No extra approval step follows clear thresholds. No platform writes occur.
3. `optimization_screen_history()` locates durable previews and batch outcomes. Resulting cases appear in the existing optimization workbench and batch filter.

Inventory-only requests send `site_id`, `timezone`, and `stock_min` (plus optional `require_all_skus_in_stock`). For stock strictly greater than 50 in Mexico, send `{"site_id":"MLM","timezone":"America/Mexico_City","stock_min":51}`. The floor applies separately to the sum of available SKU stock within each verified picture-variant group. Quantities from other groups cannot make a group eligible. Each imported snapshot records its group's stock. Inventory-only requests do not fetch orders or record sales units.

When sales filtering is requested, the four sales fields must be supplied together. Criteria require exactly `site_id`, `timezone`, offset-aware `start` and `end`, integer `sales_max` and `stock_min`, and `sales_policy: "paid_gross_units"`. For MLM, use `America/Mexico_City`. Selection means total product paid units **<=** sales_max and total available stock across every SKU **>=** stock_min. This is product-level selection, with SKU stock evidence preserved. The creation-time window is start-inclusive and end-exclusive. Only currently paid orders count; cancelled, invalid and unpaid orders do not count. Returns and refunds are not deducted from gross units. No lifetime sold_quantity is used.

Shop identity comes from BFF authorization, GET /users/me token identity and the parent account's exact child-seller/site/logistics mapping. Missing order detail, seller/site, page totals, stock quantities or unknown statuses cannot become zero. Missing individual stock or sales values exclude that product as unknown; incomplete orders/search ownership or pagination abort the whole batch.

The dedicated provider uses authenticated `/marketplace/users/{child_seller_id}/items/search`, `/marketplace/items/{item_id}`, `/marketplace/orders/search`, and `/marketplace/orders/{order_id}` through the existing fixed-origin transport. It fetches all status orders within the explicit creation window, retrieves every group member's detail and verifies ownership/site. It requires stable paging totals, rejects duplicate identities and performs a second search plus full order and product/SKU/stock detail pass to detect drift. These are observations at collection time, not an atomic platform snapshot. An order window above 1000 search results must be narrowed. A shop with more than 1000 products requires a provider with verified scan/scroll enumeration; shortening the order window cannot reduce the product count. Both limits fail explicitly. Unsupported accounts or incomplete detail schemas also fail closed.

Remote GET calls precede request-row locks and local batch writes. Odoo request authentication still opens a read transaction for identity/credentials; the application never commits another caller's transaction or holds a batch lock during remote requests. The final row lock, batch, cases, snapshots and outcome all share one savepoint. Retries with the same shop/company/request_key and digest reuse the original batch; changed criteria require a new key. Only parsed previews and outcomes are stored; platform tokens and buyer data are excluded.

Primary contracts checked 2026-11-15:
- [Official CBT orders](https://global-selling.mercadolibre.com/devsite/en_us/support-for-integrators/manage-orders-cbt)
- [Official CBT items and searches](https://global-selling.mercadolibre.com/devsite/en_us/pricing-reference/items-and-searches-global-selling)

Live account acceptance remains separate from offline correctness tests. No platform request or production database mutation is part of the test runner.

Optional `criteria.require_all_skus_in_stock: true` adds the “no broken sizes” check. Every listed variation must have explicit platform `SIZE` evidence and known available_quantity > 0. Each color/size SKU is checked separately, so one stocked black S cannot compensate for a zero-stock red S. Missing/contradictory SIZE metadata or unknown stock excludes the product as unknown. Items without variations require an explicit recognized one-size SIZE attribute (such as Unitalla or One Size). Matched snapshots preserve `sku_size_evidence` with each SKU identity, SIZE value/ID and quantity, in addition to original attributes/variations. Both detail passes include item attributes. This verifies listed variants; it does not infer an unlisted intended size range. Omitted/false retains previous behavior.

For “last 7 days sales < 2 and no broken sizes”, use explicit offset-aware site-local start/end spanning the requested seven days, `sales_max: 1` (strictly below two), `require_all_skus_in_stock: true`, and the explicitly requested total stock floor. If no total-stock floor is requested, `stock_min: 0` adds no extra floor; positive inventory of every SKU is still required by the size check.

Durable execution (timeout fix): execute now advances at most one new remote GET per HTTP call (30-second transport deadline), saves a private minimized ordered read checkpoint in the existing request outcome JSON, and returns `job_state: "running"`, `completed_reads` and `resume_action: "execute_same_preview"`. Call the same execute tool with identical preview_id/digest until a batch is returned. No worker thread continues after the response; a stopped client resumes from the last committed read. The two observation passes use separate ordered checkpoint entries even when their URLs are identical. History returns progress but never private checkpoint data. Checkpoints omit token/buyer fields, are company protected, and are capped at 8 MiB; exceeding the cap fails without a partial batch. A nonblocking transaction advisory lock covers each bounded step to prevent competing fetches. If a process dies before a read checkpoint commits, that GET alone may be repeated safely. A source/drift failure returns `job_state: "failed"`; inspect conditions before retrying the same preview, which recollects fresh evidence within its original window. The final batch transaction remains atomic and idempotent. This replaces the previous single long synchronous HTTP request, which exceeded the 120-second server/MCP deadlines on the real shop's second item pass.

Observation freshness policy: the maximum elapsed collection age is **7200 seconds (2 hours)** measured from the earliest actual remote read start. Each read checkpoint records `read_started_at` and `observed_at`; resume and finalization validate these timestamps, chronology and age. Legacy checkpoints without trustworthy timestamps and expired checkpoints return `job_state: "failed", code: "checkpoint_expired"` without a remote fetch or batch creation. That call does not recollect automatically. A later explicit execute of the same preview/digest starts fresh observations within the original frozen business window. Completed outcomes and snapshots use the actual final remote read timestamp for `observed_at`, and outcomes separately expose `committed_at`; a restart cannot make old observations appear newly fetched. Provenance retains `max_observation_age_seconds: 7200`.

## 近 7 天订单（筛选结果页）

墨西哥站「同步本页近7天订单」按当前页的商品 ID 去重，使用店铺授权访问
`GET /marketplace/orders/search`。以同步开始时刻为截止时间，查询向前 168 小时
创建且当前状态为 paid 的订单，按站点和卖家分页读取。一个商品在同一订单内只计一笔，
多个图片分组共享整条商品的订单数。页面时间为北京时间。

搜索结果按组返回。组内只有一个订单或一种商品时，直接使用组内商品和订单 ID。
对于涉及当前页的多订单多商品组，或缺失组内商品清单的记录，通过官方订单详情核实归属。
分页不完整、重复订单 ID 或归属不明时不覆盖上次结果。当前一次同步支持最多 1000 个结果组。

该列独立存储，不改变自动筛选使用的已付款件数、历史批次库存或商品优化列表的日指标。
上线时需升级 meli_optimization 模块以创建订单统计表。无需安装浏览器扩展。

# SHEIN 与 Mercado Libre México 爆款采集按搜索词首页分轮实施计划

普通新建 SHEIN 和 Mercado Libre México 任务以不同商品通过卡片初筛及视觉筛选的数量占用 result_limit。每轮使用一个搜索词的首页。满额即封存入选名单并结束筛选，再完成已入选商品的详情采图。首页用尽时若未满额，先处理本轮入选商品，再用较宽搜索词继续。

## 实施清单

- [x] **策略入口。** 在 deploy/mercado/addons/meli_optimization/models/collection_start.py 和 deploy/mercado/optimization_worker/home_collection_policy.py 为两个平台的新建任务指定新策略，按任务保存版本。分别验证两个平台的普通新建任务入口。以下 Worker 路径均相对于 deploy/mercado/optimization_worker。
- [x] **读卡与初筛。** 调整 term_search.py 的 run_term、_receive 和采集端的下一批读取指令。保存本批商品 ID、链接、首图和指标；先处理本批候选，再决定是否滚动。每词只采首页。销量须明确并达到任务配置的最低销量。评论数为可选展示字段，缺失时显示“未知”，明确为 0 时显示 0。新策略忽略 min_reviews 门槛，评论数缺失、为 0 或低于旧门槛均可进入视觉队列。评分同样只展示。在 qualifying_metrics、evidence 和最终结果校验中取消 SHEIN 评论数门槛及 Mercado 评分门槛，兼容整个 card_metrics 缺失。沿用各平台销量解析器、站点搜索词与变体原图定位。批满、累计 30 件、短暂无新增均不能作为首页结束信号。未满额时，确认页面到底且最后一批已处理，或平台明确返回空结果，才能以首页用尽结束本轮。加载超时或验证页保存进度，重试耗尽标记中断。
- [x] **视觉通过即占额。** 调整 card_only.py 的 next_round，复用 qualifying_metrics、evidence、现有批内排序和视觉规则。上衣长度和裙长不参与判定；首图不可用或归属不清记录跳过原因。每次派发视觉前检查剩余名额。视觉通过时在同一事务中校验任务执行权与余量、持久化结论和入选记录，按任务、平台、商品 ID 唯一计数。达到目标即停止本批剩余判断、后续滚动与扩词。跨词重复和回执重放均复用已有决定。
- [x] **按轮采图。** 在 interactive_dispatcher.py 将本轮结束原因区分为名额已满和首页用尽，两者均先处理本轮已入选商品。复核 card_sales_v3_pipeline.py 的 visual_budget、selection 及 visual_v3_finalize.py 的截断；第 16 次及以后的判断仍可入选。复用 gallery_download.py、research_return_bridge.py 的原图传输与对账。详情页核对商品和变体，采图或入库失败仅重试原商品，达到重试上限记录原因。失败商品保留已占名额。单件回执丢失先按键对账。
- [x] **恢复与进度。** 从持久化入选名单计算筛选进度，图库记录单独计算入库成功数。筛选已满的任务重启后仅恢复待处理详情或待对账记录。未满额且本轮结束后，由下一计划内搜索词继续，仅放宽搜索词。词用尽则以实际入选数结束。界面并列显示已入选/目标、已入库、失败和待处理；最后一个入选商品处理结束后给出最终结果。
- [x] **验收与发布。** 扩充 tests/test_term_search.py、test_card_only.py、test_card_v3_end_to_end.py、test_gallery_recovery.py，分别用一条 SHEIN 和一条 Mercado 新任务验证事件顺序，再启用新建任务默认策略。异常时回退新任务创建策略。

## 必测场景

- 以最低销量 100、旧配置 min_reviews=20 为例，销量 100 且评论数分别为未知、0、19、20 的四个不同商品均进入视觉队列；销量 99 或销量未知的商品即使有 100 条评论也不能进入。核对候选入队和最终结果校验使用相同规则。

- Mercado 卡片显示 +1000 vendidos，评分缺失或低于旧门槛、评论数缺失时，只要达到任务销量要求且卡片图可用，均可进入视觉；只有评分、评论或折扣而无销量时淘汰。两个平台分别执行以下场景。

1. 目标 10，首页中途第 10 件视觉通过，后面即使还有合格卡片也不再派发视觉、滚动或换词，随后处理已入选名单。
2. 10 件入选，8 件成功入库、2 件失败。最终展示入选 10/10、入库 8、失败 2。全程只为这 10 件启动详情采集。
3. 当前词首页只选出 3 件，即使其中 1 件采图失败，下一词的剩余名额仍为 7。所有词用尽只选到 6 件时展示 6/10。
4. 当前任务尚有名额，第 16 次视觉判断通过时可入选；跨词重复商品、重复视觉回执均只计一次。
5. 最后一件已占额但尚未开详情时重启，恢复后直接采图；入库成功后回执丢失，恢复后只计一次入库。

从仓库根目录使用项目 Python 环境执行

```sh
PYTHONPATH=deploy/mercado .venv/bin/python deploy/mercado/tests/run_optimization_worker.py
.venv/bin/python deploy/mercado/tests/run_optimization_odoo.py
node --test deploy/mercado/optimization_worker/tests/*.test.cjs
node --test deploy/mercado/tests/test_workbench_{actions,ui}.mjs
```

## 本机实测结果

2026-12-05，SHEIN #526 和 Mercado #527 各读取 1 批卡片，各完成 2 次视觉判断，均入选 1/1、入库 1、失败 0、待处理 0。两个任务在 Odoo 中均已成功结束。本机 mercado 数据库已开启普通新建任务默认策略，并通过新会话回读确认。跨轮放宽、失败保留名额与中断恢复另由自动化测试覆盖。

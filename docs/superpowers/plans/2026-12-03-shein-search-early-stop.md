# SHEIN US 搜索提前结束与 #478 恢复实施计划

目标是在已有批次足够时直接进入详情和视觉。实施范围限于 shein-home-v1。路径均相对于 deploy/mercado/optimization_worker。第 9 次领取的真实基线是一个完整首页、第二个词 28 个已提交批次、去重并排除销量冲突后 79 件销量明确、候选队列为空。扩展报 home_finish_unconfirmed。

## P0 达标建队与恢复

- [ ] 在 tests/test_home_collection_policy.py 和 tests/test_tab_receipt_store.py 先复现“3 个计划词中一个完整、一个部分完成、一个未开始，销量已达标但队列为空”。另测首词首批达标、29/30 边界、跨词重复、销量冲突及错误租约。原始第 9 次领取的账本以只读源建立临时副本，回放过程只写副本。
- [ ] 在 home_collection_policy.py 复用 shein_known_count，按任务有效计划中的 sales_known_target 判断。#478 的目标是 30；老任务缺省值按原配置解析。达标优先于 next_home_query。在详情端继续使用原有最低评论数、最低评分、最低销量及正式/补充分类。
- [ ] 在 card_sales_v3_pipeline.py 的 freeze_queue 增加 SHEIN 已提交批次建队分支。取当前有效 scope 中已验证且成功提交的首页批次；未访问词贡献空集合，部分页参与排序，正式完整页照旧。共用原排序、冲突处理、跨词合并和 product_id 去重逻辑。禁止写入虚假的 home_complete。冻结的是候选池，详情及视觉随后按任务预算和资格逐件选取。
- [ ] 在 tab_receipt_store.py 的 card_home_state 内，用已有 BEGIN IMMEDIATE 事务依次核验租约、读取已提交数据、冻结队列、记录 sales_target_reached、返回 next_page=None。事务失败整体回滚；发现队列已冻结时直接返回原队列和原顺序。冻结完成后旧批次的相同回放返回原回执，迟到的新批次不能改变冻结范围。
- [ ] 让正常采集和恢复调用同一个决策入口。检查 collector_progress.py、research_return_bridge.py 及宿主调度中所有依赖“3 个首页完成”的分支，改为依据 SHEIN 的队列冻结状态分派下一候选。恢复时先继承持久化批次并执行本地判断，再决定是否建立搜索标签。详情环节仍进入普通浏览器流程。
- [ ] 在批次提交响应中添加可选 search_complete、known_products 字段，区分“批次已提交”和“搜索已结束”。更新 shein_extension/binding.js、home_collector.js 和 collector.js：成功提交且达标时停止滚动，直接刷新候选进度。处理中断且回执未知时先查进度，已有回执直接续跑。后台先部署，扩展兼容旧响应，滚动终止信号不代替提交确认。
- [ ] 测试冻结事务中断、双请求竞争、旧租约写入和恢复两次。两次恢复所得候选 ID、顺序、首次入选依据一致，不产生重复详情或图库写入。Mercado 及其他策略继续运行原测试。

## P1 未达标时的部分结果和诊断

- [ ] 在 finishSheinHomePage 分开返回或抛出固定错误码，区分页面身份、内容脚本连接、滚动后仍有新内容、后台拒绝、后台超时或回执未知。将错误码在 research_return_bridge.py 的白名单、扩展界面和原任务诊断中贯通。记录词序、页码、最后已提交批次、销量明确数、租约、扩展版本及是否降级。去掉向上游统一返回 false 的路径；不记录页面全文或凭据。
- [ ] 对同一词的结束失败执行一次重新观察。请求结果未知先查后台；已成功则沿用回执。如果未达标、页面身份仍然有效且已有可靠批次，第二次可恢复性失败后在独立的词状态记录 partial；next_home_query 跳过该词，之前已提交的数据保留。切换租约、错商品或错搜索词不得接纳现场数据。没有可用批次的失败词单独记录，不能计为完整首页。
- [ ] 在原允许的词数和扩词上限内继续。词已用完时以实际合格候选数建队，明确显示样本不足。全部尝试都因连接问题失败且没有可信数据时报告采集失败，避免误报为市场零结果。验证码继续进入原有人工处理流程。
- [ ] 在 tests/shein_home_sales.test.cjs 中覆盖停止滚动、回执丢失、部分页换词及错误码。后台测试覆盖一个词部分完成后下一词成功、全部不足及空数据失败。

## 本机验证、上线及回退

从仓库根目录执行：

```sh
PYTHONPATH=deploy/mercado .venv/bin/python -m unittest discover -s deploy/mercado/optimization_worker/tests -p 'test_home_collection*.py'
PYTHONPATH=deploy/mercado .venv/bin/python -m unittest discover -s deploy/mercado/optimization_worker/tests -p 'test_tab_receipt_store.py'
PYTHONPATH=deploy/mercado .venv/bin/python -m unittest discover -s deploy/mercado/optimization_worker/tests -p 'test_collector_progress.py'
PYTHONPATH=deploy/mercado .venv/bin/python -m unittest discover -s deploy/mercado/optimization_worker/tests -p 'test_research_return_bridge.py'
node --test deploy/mercado/optimization_worker/tests/shein_home_sales.test.cjs
```

- [ ] 第一期先通过临时副本回放：读出 79、第二词维持 28 批、完整首页仍为 1、结束原因是 sales_target_reached、队列非空。用另一组数据验证在第 30 个有效商品所在批次提前结束，允许一个批次内超过 30。
- [ ] 在没有活跃写入时备份相关账本，记录版本，部署 Worker，再更新扩展。恢复 #478 前重新核验任务状态；若仍等待就通过正常恢复入口恢复一次，若已进入详情则从当前进度验收。禁止手工插入页面完成记录或强制改任务状态。
- [ ] 实机通过条件：后台确认队列已冻结并推进至第一条新的详情回执；记录最终合格数。若有满足视觉前置条件的候选，再验证一条视觉回执。若存在独立浏览器故障，分别报告“建队通过”和“详情未通过”。重复或越权写入、错误合并或正常任务误终止时停止启用新判断，回退代码；按已记录的结束原因兼容读取既有队列，保留回执及入库结果。

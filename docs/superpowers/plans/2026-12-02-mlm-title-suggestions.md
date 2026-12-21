# 墨西哥站联想词标题生成实施计划

> **For agentic workers:** Use superpowers:subagent-driven-development or superpowers:executing-plans. Steps use checkbox tracking.

**Goal:** 让运营得到 10 个可追溯、符合当前类目长度上限的墨西哥西语候选标题。联想优先，商品事实补足。

**Architecture:** 保留商品事实 → 关键词研究 → 标题生成三阶段。把真实联想观察保存在关键词研究结果中，标题生成消费同一快照的已保存结果。浏览器故障只影响联想来源。

**Tech Stack:** Odoo 19、Python Worker、Chrome 采集扩展、Owl 工作台。

**Spec:** [已确认设计](../specs/2026-12-02-mlm-title-suggestions-design.md)

## Global Constraints

- 仅覆盖 MLM 标题研究和候选展示。保留运营选择及确认步骤。
- 每条描述有当前商品事实支持；每条“使用平台联想”记录可追溯至真实观察。联想位置只在相关性接近时使用。
- 候选须为 es-MX；按类目 max_title_length 计数，含空格。当前样本类目 MLM7697 上限为 60。
- 沿用现有结果归档及任务归属校验。旧快照、旧候选和已在运行的旧任务须可读取。

## Review Focus

跨快照或租约的迟到回执（任务二）；类目与原题冲突（任务一）；观察成功但全词冲突（任务三）；超长或伪造引用（任务四）；历史候选被错误标记成纯事实（任务五）。

## 任务一　固定商品事实与类目上限

涉及 optimization_worker/handlers.py、facts_merge.py、addons/meli_optimization/models/workbench.py、domain/contracts.py（各路径相对 deploy/mercado）。在当前标题流程的新任务输入中加入策略版本，防止同一快照旧版空结果或旧候选被当作本次结果。已提交的旧任务继续按原契约处理。

- [ ] 用商品 MLM3217579293 建立两份脱敏夹具：“Faldas 与三件套原题冲突且组成不明”应返回缺少的事实；核实裙装套装后才允许生成 conjunto mujer falda 等前缀。商品原题、类目或联想词单独出现时，均不能推断套装件数。
- [ ] 从同一商品快照和事实产物构造标题输入，记录可引用的事实 ID、品类、已核实组成。保留标题上下文中的结构化事实，避免把联想词当作商品证据。
- [ ] 通过已有平台只读传输层解析站点商品 category_id 及类目 settings.max_title_length，记录类目、上限、来源及读取时间。相同类目可复用已核验的上限；无有效值时给出可重试原因，保留已完成的关键词成果。
- [ ] 测试类目上限为 60 及其他正整数、无上限、缺品类、换快照、同快照策略升级、重复启动。用独立提交交付输入契约。

## 任务二　让关键词任务读取真实搜索框

涉及 optimization_worker/keyword_worker_service.py、text_host.py、host_session.py、chrome_extension/home_suggestions.js、home_suggestion_ingest.py、home_suggestion_checkpoint.py。现有 home_suggestion_bootstrap.py 专门验证 research.bestseller，不能把标题任务伪装为爆款任务。

- [ ] 为 research.keywords 增加专用的联想读取请求，由关键词 Worker 通过本机宿主调用已有扩展读取能力。身份包含公司、任务、快照、输入摘要、前缀、请求 ID 与当前租约。扩展只执行输入前缀和读取下拉项，无须打开商品、翻页或锁定爆款搜索计划。
- [ ] 使用已核实的宽、窄品类前缀，建议首版最多两个，每个前缀最多接收已有协议允许的 20 条。沿用墨西哥域名、实际输入、来源、位置、时间及证据摘要校验。将结果归入当前关键词任务。
- [ ] 给本轮浏览器读取设置可配置的总超时（首版建议 20 秒）。已有合格回执时重试复用；超时、空列表和浏览器不可用分别记录。部分前缀成功时保留所得。丢弃旧租约迟到回执，不覆盖已完成结果。
- [ ] 覆盖浏览器离线、前缀不匹配、跨商品回执、超时后迟到、重复回传和两个任务并行。回归现有爆款联想读取，再提交浏览器与 Worker 接入。

## 任务三　保存可供生成标题使用的关键词

涉及 optimization_worker/home_suggestions.py、handlers.py、text_host.py 和 Odoo domain/contracts.py。输出仍使用现有关键词产物，并扩展 observations、采用的联想引用及 fallback_reason。

- [ ] 复用已有标准化、去重、品类与组成相关性排序。将爆款专用的搜索计划规则留在原入口。对每个拟采用短语核对其含义，拒绝与商品事实冲突的品类、组件、品牌、材质或场合；保存拒绝原因。
- [ ] 有合格联想时优先使用，可以一词支持多个标题。只有部分合格时保留合格项。无建议、全部冲突或浏览器不可用，且品类明确时，仍返回可用于生成标题的事实关键词。只有缺少必要商品事实时才返回 empty，并说明原因。
- [ ] 分别测试充足、一条、全部冲突、无结果、浏览器离线和缺少品类。断言前五种在商品事实明确时进入 title.generate，最后一种在页面可看到原因。提交关键词策略。

## 任务四　逐条生成、校验与局部重试

涉及 optimization_worker/text_host.py、handlers.py、Odoo domain/contracts.py、models/optimization.py。每条新候选保留现有 text 和 evidence_ids，并添加 fact_refs、suggestion_refs；来源标签由已校验引用推导。

- [ ] 给生成器提供当前快照的允许事实、已采用的联想原文和类目上限。要求自然的墨西哥西语，可以调整词序和性数；运营展开能看见实际借用的表达。出现的件数、组件、材质等具体描述要能关联到支持它的事实。
- [ ] 先逐条校验，再提交当前要求恰好 10 条的结果。核对引用归属、非空事实、联想与正文的实际关系、长度、去重。统一 NFC 后按 Unicode 码点统计最终展示文本，空格计入。候选来源和字符数由服务端计算。Worker 与后台提交入口复用同一规则，服务端以保存的事实、联想产物和类目上限为准。
- [ ] 保留已通过的候选，仅将错误原因和待补数量交给生成器；建议首版最多补写两轮。仍不足时记录已通过数和具体失败原因，禁止把残缺批次标记为成功。重试复用同轮关键词证据。
- [ ] 测试 60/61 字符、空格、西语重音、大小写重复、一条联想多标题、虚构引用、借用其他商品证据、正文添加未经核实组件、仅第十条需要补写。提交结果校验与生成逻辑。

## 任务五　运营页面与历史兼容

涉及 addons/meli_optimization/static/src/workbench.js、workbench.xml、models/workbench.py 以及 tests/test_workbench_actions.mjs。

- [ ] 每条新候选显示“实际字符数 / 类目上限”和“使用平台联想”或“仅依据商品事实”；可展开查看联想原文及商品事实。发生回退时，在任务层显示一次原因。
- [ ] 关键词为空导致生成未启动时，在标题页显示缺少的事实和可采取的操作。旧结果继续展示原文与选择入口，缺少历史来源时显示“来源未记录”。
- [ ] 测试新旧记录混合、超长提示、事实回退、空结果、选择与确认。提交 UI 改动。

## 任务六　集成测试和本机部署验收

- [ ] 在开发区运行 pytest deploy/mercado/optimization_worker/tests/test_home_suggestions.py deploy/mercado/optimization_worker/tests/test_text_host.py 及新增的关键词宿主用例，运行 python -m unittest discover -s deploy/mercado/tests -p test_optimization_domain.py 和 node --test deploy/mercado/tests/test_workbench_actions.mjs。在隔离 Odoo 数据库运行 /meli_optimization:ScreeningCase 及新增标题流程测试。记录通过数；验证旧版爆款搜索及标题选择入口。
- [ ] 开发区提交并推送开发分支，Mac 部署目录快进拉取同一提交；按改动范围重载 Odoo、关键词 Worker、文本宿主及扩展（扩展有改动时），核对版本与服务健康。
- [ ] 用案例 #281、商品 MLM3217579293 的 Black 变体验收。先查当前快照和原图；需要时同步原图并从新快照启动标题优化。只有证据能判明套装组成时才用裙装套装前缀。验证真实下拉原文能在候选中追溯，逐条检查长度和事实，最后在候选页查看结果。
- [ ] 现场若平台无合格联想，仅记为事实回退通过；另用已核实品类且确实出现联想的 MLM 商品验证真实联想链路。用测试夹具稳定覆盖离线与冲突情形。验收记录包含任务与快照 ID、使用的前缀、观察数、可用数、来源分布、上限和最终数量。
- [ ] 如部署出现回归，退回上一已验证提交并重载相同组件；保留已有历史产物。验收范围结束于候选和选择界面。

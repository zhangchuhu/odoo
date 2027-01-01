# 从搜索词采集

在链接优化工作台打开「从搜索词采集」，选择平台并填写一个搜索短语。可直接使用西语或英文，例如 `vestido de encaje` 和 `lace midi dress`。输入的搜索词会原样用于搜索，不自动翻译、改写或扩词。

- Mercado Libre México 只读默认排序第一页。
- SHEIN US 先读 Most Popular，再读 Top Rated，各限第一页。
- SHEIN México 在墨西哥站按 Más populares 和 Mejor valorados 各读第一页，支持 `500+ vendidos`、`1,2 mil+ vendidos` 和英文销量标签。商品链接入口直接粘贴 `https://www.shein.com.mx/…-p-商品编号.html`。两站按站点和商品编号分别入库。
- 两个 SHEIN 站点的第一轮结果保存在任务中，第二轮失败重试时接续。两轮均完整回传后才创建商品任务。
- 最低销量默认 500，按首页销量标签可确认的下限判断，包含等于门槛的商品。销量未知仅在门槛为 0 时放行。期望结果数默认 15，仅用于对照进度，所有符合条件的商品都排队。
- 特征留空则不限制。填写多个特征时用空格分隔，每个词都要出现在标题或系统从标题识别出的中文特征中。指定人群时也需要英文或西语标题中有对应人群词。此入口不依赖参考图或相似度评分。
- 同一批次按商品 ID 去重，多次命中时保留达标且已读销量更高的记录。商品详情采集当前主图库，复用商品链接采集的入库规则，允许颜色未知。原图存入公司共享爆款图库。

## 采集窗口

搜索首页和商品详情共用一个专用窗口。窗口中的固定标识页和说明页请保留。同公司、同平台连续采集搜索词商品时，Worker 结束上一件后，扩展在原详情标签页切换到下一件，更新任务标记。上一件的授权随操作结束失效。队列结束时关闭最后一个任务页。

等待验证的页面保留给原任务。用户移动、固定或改动页面，或 Chrome 重启后无法确认原标签身份时，扩展保留无法确认归属的页面，按需创建新页。普通链接采集和搜索首页不参与详情页复用。

## 查看和恢复

批次有失败商品时，编辑人员可点击「一键重试失败项（数量）」。系统会把本批次中仍处于失败状态的商品重新排队，并提示实际重试件数。采集中也可操作。已入库、排队中、采集中、等待验证和已取消的商品保持原状，首页不会重新采集。

展开「查看匹配商品」可核对标题、来源排序、首页销量及各自进度。单件可重试或取消，取消剩余商品不删除已入库的图片。平台要求验证时，同公司同平台的后续搜索词任务暂停。展开有待验证商品的批次，打开原验证页，完成验证后点「验证后继续」。其他平台和普通商品链接任务仍可执行。

SHEIN 商品验证完成后，如果原标签页仍停在验证地址，点击「验证后继续」会核对原窗口、标签页和返回商品，再在原页重新加载该商品一次。若平台再次要求验证，任务继续等待。仅点击「打开验证页」不会发起重试。原图采集会先确认连续两次读取到的图库一致，再按顺序读取大图。

SHEIN 扩展 0.10.14 按当前图库中非视频缩略图的位置逐张点击。放大层打开时只读取放大层。缩略图地址刷新或重复不影响定位。即使多个位置共用同一张缩略图，也会依次点击并读取各自的原图。商品身份或规格变化、图片数量变化、可确认的换序、缺图或原图重复仍会阻止提交。每个位置都需连续两次读到同一张可信原图。

当 SHEIN 主图库停在视频、没有可用大图时，扩展会在初始化期间尝试一次切换到第一张非视频照片。仅在商品匹配、主图库和缩略图列表唯一、当前项确认为视频时执行。切换后仍需连续两次读到一致的图库，逐张核验原图。不会使用视频封面或缩略图代替原图。

## SHEIN 详情采集诊断

SHEIN 扩展 0.10.11 及配套 Mac 进程会在详情采集失败时附上最后观察到的阶段。例：`未收到原图清单 · 原图读取 3/6 未切换到目标图 selection_stuck (8100ms)` 表示点击采集后第 8100 毫秒，第三张图仍未切换到指定位置。耗时从按钮点击开始累计。`started` 只说明步骤开始，无法据此断定该步骤已失败。旧记录不会补写。

在采集 Mac 的部署仓库根目录，按**子任务 ID**查询各次执行。以下示例使用子任务 35，时间为北京时间。

```sh
sqlite3 -readonly .local/optimization-codex-worker/detail-tabs.sqlite3 \
  "SELECT number, datetime(observed_at,'+8 hours'), command, result, reason
   FROM events WHERE job=35 AND command IN ('detail_target','detail_step','detail_receipt','detail_end')
   ORDER BY number,rowid"
```

- `detail_target` 记录本次页面授权。缺失时只能说明没有观察到有效授权请求，不能据此确认点击是否成功。
- `detail_step` 记录标题、初始化、逐张切换、复核、商品信息和提交。重点核查 `selection_stuck`（未切换）、`duplicate_source`（重复原图）、`gallery_thumbnail_only`（未找到合格主图）、`gallery_changed`（图库发生变化）和 `bridge_error`（原生通信失败）。
- 初始化事件 `video_to_photo` 表示已尝试切图。后续出现 `photo` 表示已进入原图读取，`video_switch_stuck` 表示等待后仍停在视频上。
- `detail_receipt` 记录原生端接收或拒收原因。若同时有 `receipt_rejected`，以原生端的具体原因定位。清单接收成功后仍需下载原图并完成入库。
- `detail_end` 记录 Worker 检查回执时的状态、进程退出码、Codex 返回分类和本次耗时。进程尚未退出时 `exit` 为空。`no_receipt` 配合最后的 `started` 可用于排查进程是否提前结束，不能证明后续一定会收到清单。
- 诊断通道与回执通道独立，通信中断时可能缺少事件。诊断不会补交清单、延长等待或触发重试。

## 上线检查

仅更新详情页复用功能时，同步 Worker 和原生消息宿主、重载 Mercado 绑定版扩展 0.2.12 并重启详情采集进程即可。复用状态保存在本机 `detail-tabs.sqlite3`，无需升级 Odoo 或变更 SHEIN 扩展。完整安装按下列步骤执行。

1. 等在途采集结束。同步同一版本的 Odoo 插件、Mac 采集代码和原生消息宿主。升级 `meli_optimization` 并刷新工作台资源。本功能复用 `meli.optimization.detail.link` 表。
2. 在运行采集的 Mac Chrome 配置中重新加载现有的两个绑定版扩展。核对 `optimization_worker/chrome_extension` 为 0.2.12，`optimization_worker/shein_extension` 为 0.10.14。沿用原绑定和专用窗口。允许 SHEIN 扩展访问 `https://www.shein.com.mx/*`，刷新已打开的工作台和采集页。
3. 重启现有 `local.odoo.optimization-detail-link` 进程。只运行一个消费者。确认普通链接任务仍可见，独立采集和链接采集的列表中没有混入搜索词批次。
4. 在测试公司分别提交美客多墨西哥站、SHEIN 美国站和 SHEIN 墨西哥站的搜索，核对各站点的范围、去重数量、销量门槛和入库原图。页面排序、搜索词、归属或完整性无法确认时，检查扩展版本和任务页面后再重试。

## 离线验证

从仓库根目录运行以下命令。浏览器测试需要 Playwright 和本地 Chromium，所有商品页均由本地模拟页面提供，原生消息桥由测试替身接收。

```sh
A=deploy/mercado/optimization_worker
PYTHONPATH=deploy/mercado:$A/tests .venv/bin/python -m unittest test_keyword_collection test_detail_link_receipt test_shein_homepage
node --test "$A/tests/test_detail_windows.cjs" "$A/tests/keyword_home.test.cjs" deploy/mercado/tests/test_workbench_actions.mjs
PYTHONPATH=deploy/mercado .venv/bin/python "$A/tests/fixtures/run_keyword_tabs.py"
.venv/bin/python "$A/tests/fixtures/run_keyword_home.py"
.venv/bin/python "$A/tests/fixtures/run_shein_video_gallery.py"
```

在隔离 Odoo 测试库使用 `--test-tags /meli_optimization:DetailLinkCase` 检查批次、断点、公司隔离、图库复用和验证阻塞。全套模块测试包含提交事务的并发用例，复跑时使用全新的测试库。

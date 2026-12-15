# 公司图库与服装参考图选择 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 运营人员按商品链接选定的颜色建立公司图库，维护图片，在「图片与质检」混选商品原图与公司图，并按当前商品颜色逐构图生成和质检。

**Architecture:** 使用独立主记录、不可变版本和有序明细，复用详情链接采集、隐藏 case、artifact 和 COS。采集与人工上传在 COS 核验后切换版本。生成提交时冻结选图，工作进程逐构图选取子集，质检追溯实际输入。

**Tech Stack:** Odoo 19、PostgreSQL 16、Python、Owl、Chrome 扩展、macOS launchd、腾讯云 COS、Node Test、Playwright。

**Spec:** [2026-12-15 已批准设计](../specs/2026-12-15-company-garment-library-design.md) · 设计基线 `ff347255d` · 业务基线 `500e24902`。

**执行状态**　13 项开发任务已完成隔离验证，逐项复审记录见 Git 提交。勾选表示对应开发步骤及其测试已执行，正式发布和线上验收仍待开展。文末附[开发决策与验证边界](#开发决策与验证边界)。

## Global Constraints

- 方案 A。公司图库独立，爆款图库继续提供目标构图。保留原入口、原图、历史计划、人工确认、变体核验及发布流程，不迁移旧图库，不自动上架。
- 只接受 HTTPS 的 `www.temu.com`、`us.shein.com`、`www.mercadolibre.com.mx`、`articulo.mercadolibre.com.mx`。只采集链接选中的颜色，每个颜色变体单独建档，同色不同尺码共用一条记录。
- 首期仅对已接入 COS 的公司 1 开放写入。只读可浏览，编辑者可采集、增删和生成。JPEG、PNG、WebP 单张不超过 8 MiB。删除仅解除关联。
- 重采成功整批替换采集图，保留最新人工图。按 SHA-256 去重，人工来源优先。允许已删除的采集图再次出现。失败不影响上一个可用版本。
- 每页 20 条，按最近成功变更时间及记录 ID 倒序。相同权限下 1 到 20 行 SQL 增量目标不超过 3 次，不逐图回读 COS。
- 一次最多选一条公司图库颜色记录，可另选当前商品原图。目标构图来自一条爆款图库记录。每张构图只从已勾选集合取 1 至 9 张有效图，同色依据计入上限，异色图仅用于结构和细节。
- 只做增删和选图。修图、抠图、拖动排序、跨公司图库记录组合和在线恢复版本不在首版范围。

## Review Focus

1. 同一 MLM 刊登从 MLMU 和直链进入时同色应合并，只有尺码或跳转丢色应拒绝。任务 1、2。
2. 两人同时首次提交同色链接，旧任务最后完成。只允许一个主记录且较新成功批次胜出。任务 3、6。
3. 取消后 COS 才回执，或队列已清空但关联摘要错误。两种情况均不得切版。任务 6。
4. 切换商品或颜色时上一请求晚到，不得替换当前勾选。取消弹窗要恢复已确认内容。任务 8、12。
5. 同色依据与另一来源同图，去重后仍可追溯。第 10 张以后的依据也必须计入每个构图的 9 张上限。任务 9、11。

---

## 交付顺序与文件分工

一条依赖链分三段验收。任务 1–6 交付可恢复的入库与增删，7–8 交付可浏览的图库，9–13 交付混合选图、生成、质检及上线演练。任务 13 通过前保持新入口关闭。每项在同一代码基线上先写测试，验证预期失败后实现，复测通过再单独提交。每个提交前运行 `git diff --cached --check` 并核对暂存清单，禁止提交运行配置、真实图片、回执、密钥和备份。

以下缩写从仓库根目录执行，后文路径和命令均沿用此 Shell。`orm` 使用临时 PostgreSQL、独立数据目录及禁外网测试环境。先分别运行 `orm`、`ui`、`worker test_detail_link_receipt test_outfit_plan` 记录基线。浏览器测试需本机 Chrome，缺依赖须单列，不能按通过计。

```bash
R=deploy/mercado
M="$R/addons/meli_optimization"
B="$M/models"
T="$M/tests"
U="$M/static/src"
W="$R/optimization_worker"
D="$R/scripts"
PY=.venv/bin/python
export PYTHONPATH="$PWD:$PWD/$R:$PWD/$R/addons"
orm() { "$PY" "$R/tests/run_optimization_odoo.py" "$@"; }
ui() { node --test "$R/tests/test_workbench_actions.mjs" "$R/tests/test_workbench_ui.mjs"; }
worker() {
    local suite
    for suite in "$@"; do
        "$PY" -m unittest discover -s "$W/tests" -p "$suite.py" -v || return 1
    done
}
```

| 范围 | 新增文件 | 修改点与职责 |
|---|---|---|
| 颜色证据 | `$M/domain/garment_color.py` | `$W/{chrome_extension,shein_extension}/detail_link_*.js`、`chrome_extension/temu_detail.js`、`detail_link_receipt.py` 传递并核实所选色 |
| 记录与写入 | `$B/garment_library.py`、`garment_media.py`、`garment_upload.py`、`garment_finalize.py` | `$B/detail_link.py`、`$W/detail_link_worker.py` 分流，`$M/security/` 权限，`$D/` 安装完成检查进程 |
| 工作台 | `$B/garment_read.py` | `$U/workbench{.js,.xml,.scss}`、`workbench_helpers.js` 共用筛选、分页、选图和预览 |
| 生成 | `$B/garment_generation.py`、`$M/domain/garment_selection.py` | `$B/{library,optimization,workbench}.py` 固化来源、校验任务与回执，`$W/` 适配、选图、质检 |
| 验收 | `$T/test_garment_*.py`、`$W/tests/test_garment_*.py`、`$R/docs/company-garment-library.md` | 复用现有离线浏览器、Odoo、Node 测试及部署检查 |

### 跨任务契约

- 所有新增 `$B` 模型在 `$B/__init__.py` 登记，新增 `$T` 测试在 `$T/__init__.py` 登记。RPC 位于 `meli.optimization.case`。业务记录和明细用正整数 ID，拒绝布尔值。任务 payload 的 artifact ID 统一使用十进制字符串。浏览器不提供公司 ID、隐藏 case、摘要、COS 地址或目标色真值。
- `garment.enabled` 为 Odoo 系统参数，缺省 `0`。`_garment_access(write: bool = False) -> None` 校验当前公司和角色，读用 `_authorize("worker")`，写用 `_authorize("editor")`，写入另查开关、公司 1、`_image_mode(cr) == 'cos_direct'` 和三个 COS 表。关闭时禁止新提交、隐藏新入口，授权读取、取消、已有任务收尾和历史重试仍可用。
- 工程默认值包括完成检查进程、退避时间、等待超时、缩略图制作和开关名称。上线演练根据实测调整，保持设计中的颜色、权限和覆盖规则不变。
- 请求键用 UUID。同公司同键同内容返回原结果，即使版本随后已变更。先核实权限，再查幂等记录，再验新请求版本。冲突返回明确提示。采用数据库唯一约束和 Odoo 事务重试，遇到并发快照不可见时重开事务，禁止在已回滚的游标中继续写入。
- 测试用 `$T/garment_common.py` 逐项补充 `GarmentCase(TransactionCase)`，构造公司 1、第二公司、只读和编辑用户、隐藏 case、合成小图和模拟 COS 表。摘要从图片字节计算。跨事务测试只在临时库使用两个独立游标、同步屏障与清理函数。下列断言截取自具名用例，业务名变量均由该用例按描述建立。

## 第一段　选色、采集与 COS 入库

### Task 1: 将商品、颜色和图片绑定到同一份证据

**Files:** 新建 `$M/domain/garment_color.py`、`$W/tests/test_garment_color.py`。复用 `$M/domain/detail_link.py` 的 `parse_detail_link` 和 `collection_url`。

**Interfaces:** `resolve_color(target: dict, receipt: dict) -> dict` 返回 `{platform,item_key,color_key,color_name,sku,images,evidence}`，不可靠时抛 `ValueError`。由 worker 按 `detail_link_receipt.py` 的 `_domain` 导入方式调用。

- [x] **1. 写失败测试**。`test_listing_alias_size_and_color` 建立同 MLM 刊登的两种入口、两个尺码和两色。`test_ambiguous_selection` 依次传入默认色、仅尺码、颜色冲突、跳转丢色、图片串色和两种颜色规范化重名。
```python
assert direct["item_key"] == catalog["item_key"] == "MLM2450456013"
assert direct["color_key"] == larger["color_key"] != black["color_key"]
with self.assertRaises(ValueError):
    resolve_color(target, ambiguous)
```
- [x] **2. 验红**。`worker test_garment_color` 应报缺少 `garment_color`。
- [x] **3. 实现纯函数**。回执新增同级 `color_evidence`，包含 `item, listing, selected_id, selected_name, options, matched_selectors, images`。`options` 为各色的 `{id,name,sku_ids,spec_ids}` 数组。校验最终链接、选中项、显式选择器与有序原图清单一致。仅明确定位或可证明单色时接受。使用已验证 MLM 刊登或平台商品号，颜色键优先 `id:原值`，缺 ID 才用商品内唯一的 `value:NFC原值去首尾空白`，保留原文。禁止翻译、模糊匹配和按首图猜色。
- [x] **4. 验绿**。`worker test_garment_color test_detail_link_receipt` 应全绿且实际执行用例。
- [x] **5. 提交**。
```bash
git add "$M/domain/garment_color.py" "$W/tests/test_garment_color.py"
git commit -m "feat: resolve verified garment colors from detail evidence"
```

### Task 2: 两套 Chrome 扩展输出三平台选色回执

**Files:** 修改 `$W/{chrome_extension,shein_extension}/detail_link_{read,panel,background}.js`、`$W/chrome_extension/temu_detail.js`、`$W/detail_link_receipt.py`、`$W/tests/test_detail_link_receipt.py`、`$R/tests/test_detail_link_browser.py`。

**Interfaces:** 扩展读取结果在 `observation` 外增设 `color_evidence`，沿用 `receive(private, message, platform) -> dict`。公司采集在任务 4 强制调用 `resolve_color`，旧回执允许不带此字段。

- [x] **1. 写失败测试**。`test_selected_color_receipts` 每个平台用离线 DOM 跑选中色、同色换码、另一色、默认色、丢色和冲突。`test_evidence_bound_to_attempt` 重放错误 tab、epoch 与旧回执。
```python
assert receipt["color_evidence"]["images"] == [front, back]
assert other_color_url not in receipt["color_evidence"]["images"]
assert receive(private, stale, platform) == {"ok": False}
assert receive(private, legacy, platform)["ok"]
```
- [x] **2. 验红**。`"$PY" -m unittest discover -s "$R/tests" -p test_detail_link_browser.py -v` 应缺少选色证据。
- [x] **3. 实现读取和透传**。Temu 将规格、SKU、首图相互核实，SHEIN 核对商品号与选中颜色款，美客多核对 MLMU 对应刊登、颜色属性及图片组。缺证据时保留旧读取能力并让新入口报错。沿用授权、URL、窗口、标签页、epoch、单次落盘与验证窗口限制。禁止切色遍历，保持 `gallery_event` 的严格字段。
- [x] **4. 验绿**。重跑第 2 步和 `worker test_detail_link_receipt test_garment_color`，三个站点均须有通过和拒绝样本。
- [x] **5. 提交**。
```bash
git add "$W"/{chrome_extension,shein_extension}/detail_link_{read,panel,background}.js "$W/chrome_extension/temu_detail.js" "$W/detail_link_receipt.py" "$W/tests/test_detail_link_receipt.py" "$R/tests/test_detail_link_browser.py"
git commit -m "feat: carry selected color evidence through detail receipts"
```

### Task 3: 独立记录、版本与权限

**Files:** 新建 `$B/garment_library.py`、`$T/garment_common.py`、`$T/test_garment_library.py`，修改模型与测试登记、`$M/security/{security.xml,ir.model.access.csv}`。

**Interfaces:** `_garment_access(write=False)`、`_garment_apply(identity: dict, operation: str, images: list[dict], actor_id: int, *, expected_version=None, job_id=None, metadata=None) -> int` 返回版本 ID。仅供内部已验证输入使用，操作为 `collect/upload/remove`。`identity` 取任务 1 的三项业务键，公司取执行环境。新增图片字典包含来源、原图和缩略图的 ID 与摘要、来源任务或上传者及上传序号。删除传 `[{"line_id": 具体明细ID}]`。

- [x] **1. 写失败测试**。`test_replace_preserves_manual_and_restores_removed` 构造采集 8、删 2、补 3、重采 8。`test_manual_digest_priority`、`test_stale_or_foreign_write`、`test_two_first_writers` 覆盖同图转人工、旧版提交、跨公司与并发首建。
```python
assert len(version.line_ids) == 11 and len(old.line_ids) == 8
assert [line.origin for line in version.line_ids] == ["collect"] * 8 + ["upload"] * 3
assert len(same_identity) == 1
with self.assertRaises(AccessError):
    version.unlink()
```
- [x] **2. 验红**。`orm` 应显示未注册 `meli.optimization.garment`。
- [x] **3. 建表和写入规则**。沿用 `protected`、`_internal_only=True`、`_append/_set`，所有表按 `company_id` 隔离，授权读、禁通用增改删。使用 Odoo 默认表名，将下表模型点号改为下划线并加 `meli_optimization_` 前缀。

| 模型后缀 | 关键字段与约束 |
|---|---|
| `garment` | `company_id,platform,item_key,color_key` 唯一，另存 `color_name,sku,url,title,listed_on,metadata,search_text,upload_case_id,current_version_id,last_collect_id,changed_at`。索引 `(company_id,changed_at DESC,id DESC)` 及 `(company_id,platform,listed_on)` |
| `garment.version` | `garment_id,previous_id,actor_id,operation,job_id,metadata`，时间沿用 `create_date`，非空 `job_id` 唯一，关联不可级联删除 |
| `garment.line` | `version_id,position,origin,artifact_id,digest,thumb_id,thumb_digest,job_id,uploader_id,upload_seq`，版本内位置及摘要分别唯一，保留来源任务或上传者 |

  对身份做事务级 advisory lock，再锁主行、清 ORM 缓存并重读。首建仅允许来自已验证采集。采集用新批次加最新人工集，上传追加人工图并移除同摘要采集图，删除仅过滤所选当前明细。按采集、人工各自顺序重建版本，重复人工图无变化不增版。仅采集成功更新商品字段和最后成功任务。原子切换指针，保留旧版本。创建独立隐藏上传 case，客户端不可指定。
- [x] **4. 验绿**。`orm` 全绿，历史明细未改，空版本合法，隐藏 case 不进入业务列表。
- [x] **5. 提交**。
```bash
git add "$B"/{__init__,garment_library}.py "$T"/{__init__,garment_common,test_garment_library}.py "$M"/security/{security.xml,ir.model.access.csv}
git commit -m "feat: version company garment galleries with scoped immutable lines"
```

### Task 4: 公司图库采集分流和重采保护

**Files:** 修改 `$B/detail_link.py`、`$W/detail_link_worker.py`、`$T/test_detail_link.py`。新增 `$W/tests/test_garment_collect.py`、`$B/garment_media.py`。

**Interfaces:** 新增 `workbench_garment_collect(url: str, request_key: str, garment_id: int | None = None, expected_version: int | None = None) -> int`、`workbench_garment_jobs() -> list[dict]`、`workbench_garment_action(job_id: int, action: str) -> bool`。沿用 `workbench_detail_link_preview(url)`、`observe(job, private)` 的三元组和 `_finish(variant, metadata, observed_at)`。

- [x] **1. 写失败测试**。`test_destination_isolation`、`test_recollect_wrong_color`、`test_resume_manifest_changed` 验证两种入口、同键异目的、指定重采换色、旧断点与无证据回执。
```python
assert job.state == "waiting_cos" and not job.library_id
assert bestseller_count_after == bestseller_count_before
assert job.id not in [j["id"] for j in ui.workbench_detail_link_jobs()]
assert not resumed_with_new_color
assert pair["thumb_id"] and pair["digest"] == original_sha256
```
- [x] **2. 验红**。`orm` 应缺公司采集方法，`worker test_garment_collect` 应未拒绝缺色证据。
- [x] **3. 实现分流**。`detail.link` 增 `destination=bestseller|garment`，旧数据及旧入口默认 `bestseller`，新增 `requested_garment_id,garment_id,submitted_by,color_evidence,expected_count,next_check_at` 与 `waiting_cos/superseded`。共用私有提交函数，原 `(company_id,request_key)` 唯一键再核对目的、规范链接和重采目标。提交时验证预期版本，实际收尾允许期间人工编辑。旧任务按目的缺省值补齐，待处理查询索引建在 `(destination,state,next_check_at,id)`。两个列表和三个操作 `retry/focus/cancel` 均在 sudo 前鉴权并限制公司、目的和合法状态。明确重采立即关联目标供进度展示。
- [x] **4. 接入采集器**。公司任务将任务 1 结果放入 `metadata["garment"]`，独立校验重采身份，断点签名加入身份及有序图片。逐图复用下载、校验、隐藏 case 和现有超时重试。在 `garment_media.py` 新增 `stage_pair(case, raw: bytes, mime: str) -> dict`，定义在 Odoo 端，由隐藏 case 的私有方法 `_garment_stage(raw, mime)` 调用，worker 测试用替身。用 Pillow 校正方向、等比缩至长边最多 300 像素、转为 WebP。原图和缩略图经现有上传方法写入同一隐藏 case，返回 `artifact_id,digest,thumb_id,thumb_digest`。采集断点仍保留原有 `sha256`，其值等于 `digest`。爆款路径不生成这份副本。`_finish` 在爆款写入前分支，仅保存完整清单和采集字段、转等待 COS。`reconcile_tabs` 对进入等待 COS 的记录立即释放采集页。中断可续，取消不可复活。
- [x] **5. 验绿**。`orm && worker test_garment_collect test_detail_link_receipt` 全绿，旧入口仍仅写爆款。
- [x] **6. 提交**。
```bash
git add "$B"/{detail_link,garment_media}.py "$W/detail_link_worker.py" "$T/test_detail_link.py" "$W/tests/test_garment_collect.py"
git commit -m "feat: route direct collection to a separate garment destination"
```

### Task 5: 人工多图增删和逐文件状态

**Files:** 新建 `$B/garment_upload.py`、`$T/test_garment_upload.py`，更新模型与测试登记、两份权限文件。复用 `$B/library.py` 的 `workbench_upload_garment`、`$B/optimization.py` 的 `Artifact._create`。

**Interfaces:** `workbench_garment_upload(garment_id: int, expected_version: int, request_key: str, data: str, mime: str) -> dict` 返回 `{id,state}`。`workbench_garment_remove(garment_id: int, expected_version: int, line_ids: list[int]) -> int` 返回版本 ID。`workbench_garment_upload_action(upload_id: int, action: str) -> bool` 支持 `retry/cancel`。

- [x] **1. 写失败测试**。`test_upload_bytes_and_scope` 构造恰好 8 MiB 合法图、超 1 字节、伪 MIME、损坏数据、关闭 COS、第二公司。`test_partial_upload_and_remove_all` 验证一个坏文件不影响其他文件，重复请求不再建 artifact，旧版删除拒绝。
```python
assert first == replay and first["state"] == "waiting_cos"
assert staged.artifact_id.case_id == garment.upload_case_id != product_case
assert not empty.line_ids and old.line_ids.exists()
assert cos_delete.call_count == 0
```
- [x] **2. 验红**。`orm` 应缺上传或删除 RPC。
- [x] **3. 实现逐文件操作**。新建 `garment.upload`，保存公司、图库、提交版本、UUID、摘要、上传者、artifact、状态、错误码、`next_check_at` 和完成版本，索引 `(state,next_check_at,id)`。公司与 UUID 唯一。锁主行检查版本，先限制编码长度，再严格解码、校验真实格式、字节和摘要，使用任务 4 的 `stage_pair` 写入该记录的隐藏 case，保存原图和缩略图两对 ID 与摘要。状态 `waiting_cos/done/failed/cancelled`。验证失败逐文件返回可读错误，未入队文件保留浏览器重选入口。待处理文件按提交 ID 排序，暂存期间不可勾选。删除只收本版明细，校验非空、唯一和归属后调用 `_garment_apply`，允许删空。
- [x] **4. 验绿**。`orm` 全绿，模拟读写路径未产生数据库原图回退，未删除 COS 对象。
- [x] **5. 提交**。
```bash
git add "$B"/{__init__,garment_upload}.py "$T"/{__init__,test_garment_upload}.py "$M"/security/{security.xml,ir.model.access.csv}
git commit -m "feat: stage manual garment uploads and remove selected version lines"
```

### Task 6: 等待 COS、原子切版和故障恢复

**Files:** 新建 `$B/garment_finalize.py`、`$T/test_garment_finalize.py`、`$D/run_garment_finalize_local.sh`、`$D/install_garment_finalize.py`。修改模型和测试登记、`$B/{detail_link,garment_upload}.py`。对照 `$D/cos/{schema.sql,primary.py,inventory.sql}` 和 `$M/domain/media_store.py`。

**Interfaces:** `_garment_ready(images: list[dict], company_id: int) -> bool`、`_garment_finalize_one(kind: str) -> bool`，后者在 case 模型按 `collect/upload` 消费一条到期记录。独立 launchd 服务 `local.odoo.garment-finalize`，不依赖 Web 的 cron 或浏览器。

- [x] **1. 写失败测试**。`test_verified_link_not_queue_absence` 模拟空队列、错桶、错公司、错摘要、缺一张。`test_cancel_before_ack_and_reboot`、`test_interleaved_manual_edit_and_old_completion`、`test_recapture_after_upload_failure` 覆盖重启、取消、重复完成、并发增删、旧采集迟到与失败重试。
```python
assert not ready_without_link and not ready_with_wrong_digest
assert after_cancel.current_version_id == previous
assert older.state == "superseded" and current.last_collect_id == newer
assert current.current_version_id.line_ids.filtered(lambda x: x.origin == "upload").mapped("digest") == latest_manual
```
- [x] **2. 验红**。`orm` 应缺 `_garment_finalize_one`。
- [x] **3. 实现完成检查**。用 `FOR UPDATE SKIP LOCKED` 锁到期任务，重读状态，批量连接 artifact、`mercado_cos_link`、`mercado_cos_object`。核对 artifact、所属 case、公司、摘要、public 维度、配置桶、有效对象键、大小和 `verified_at`。不得仅看缓存或队列是否为空。清单必须非空、顺序完整、逐图对应且数量等于 `expected_count`。不改现有公开分类。原图和缩略图均须核验，通过后按原图计数。等待时不持有主行锁。
- [x] **4. 实现切版与恢复**。按任务 3 锁顺序重读最新主记录，已成功的较大采集 ID 阻止旧批次覆盖。`_garment_apply` 与任务完成同事务提交。人工图的 `upload_seq` 取原上传 ID 并按其排序，独立完成，重试不恢复用户后来主动删除的已完成上传。取消或过期批次永不自动切版。持久检查间隔 5、10、20、40、60 秒封顶，连续等待 30 分钟转可重试失败，清单或摘要冲突立即失败。重试先核对原关联，仍排队则复用队列，暂存文件丢失时采集重新下载、人工提示重新选择文件。原 COS 上传退避由 `primary.py` 保持。
- [x] **5. 安装进程代码**。参照 `run_detail_link_local.sh` 做 `db_target` 和 `check_cursor` 双检查，启动 Odoo shell。交替取两类任务，每条独立事务，最多 20 条一轮，空闲睡 5 秒，出错回滚并记录任务 ID 和错误码。独立安装器用 `/bin/sh` 启动脚本，`KeepAlive` 和 15 秒节流，重复安装校验工作目录。此步仅生成脚本。
- [x] **6. 验绿**。`orm && sh -n "$D/run_garment_finalize_local.sh" && "$PY" -m unittest discover -s "$D/cos" -p test_primary.py -v` 全绿。断开再开新游标后仍能完成，失败任务保留上个可用版本。
- [x] **7. 提交**。
```bash
git add "$B"/{__init__,garment_finalize,detail_link,garment_upload}.py "$T"/{__init__,test_garment_finalize}.py "$D"/{run_garment_finalize_local.sh,install_garment_finalize.py}
git commit -m "feat: finalize verified garment images with restartable COS checks"
```

## 第二段　公司图库工作台

### Task 7: 服务端分页、封面和详情

**Files:** 新建 `$B/garment_read.py`、`$T/test_garment_read.py`，更新模型和测试登记，核对 `$M/controllers/cos_images.py` 的 `media` 路由。

**Interfaces:** `workbench_garment_capabilities() -> dict` 返回 `{enabled,can_edit}`。`workbench_garments(filters: dict, page: int = 0) -> dict` 返回 `{rows,total,page,limit}`，页码从 0 起。`workbench_garment_detail(garment_id: int) -> dict` 返回 `{id,version_id,color_name,lines,uploads}`，明细含 `id,origin,position,digest,artifact_id,thumb_id`。

- [x] **1. 写失败测试**。`test_page_bounds_and_query_count` 依次使用 0、1、20、21、365 条，相同权限、相同预热、清空记录缓存后用游标 `sql_log_count` 差值测量。`test_filters_preview_and_hidden_cases` 验证六类关键词、日期两端、零值、跨公司详情和媒体路由。
```python
assert (last["page"], last["total"], len(last["rows"])) == (18, 365, 5)
assert sql20 - sql1 <= 3 and cos_reads.call_count == 0
assert row["sales"] == 0 and row["rating"] is None
assert row["cover_id"] == line.thumb_id.id != line.artifact_id.id
```
- [x] **2. 验红**。`orm --http` 应缺列表方法。
- [x] **3. 实现查询**。限制当前授权公司。`query` 匹配商品 ID、SKU、标题、链接、颜色、视觉特征，`platform/dateFrom/dateTo` 严格校验。按约定排序，空集页码 0，越界回末页。先查总数和当前页，再批量读当前版本的首张采集图、第一张可用图、去重计数、人工计数和最新任务状态。返回设计表中所有字段，数值缺失用 null。仅详情查全组和未完成上传。封面和网格只返回或请求 `/optimization/media/<thumb_id>/300`。当前私有图片路径可能回退到原始文件，因此传独立缩略图 ID，缺失显示占位并记录异常。用户放大后才按原 artifact ID 取 800 或 original。
- [x] **4. 验绿**。`orm --http` 全绿，写下两组 SQL 实测值，以及 0 和 21 条的边界结果。
- [x] **5. 提交**。
```bash
git add "$B"/{__init__,garment_read}.py "$T"/{__init__,test_garment_read}.py
git commit -m "perf: page scoped garment records and batch cover lookups"
```

### Task 8: 图库入口、采集进度与图片管理

**Files:** 修改 `$U/workbench.js`、`$U/workbench_helpers.js`、`$U/workbench.xml`、`$U/workbench.scss`、`$R/tests/test_workbench_{actions,ui}.mjs`。

**Interfaces:** `loadGarments(page, filters, scope) -> Promise<void>`，`scope` 为 `page/picker`。`openGarment(id, scope)`、`submitGarmentLink()`、`uploadGarments(files)`、`removeGarments(lineIds)` 使用任务 4、5、7 的 RPC。

- [x] **1. 写失败测试**。`garments skip overview and ignore stale replies` 用可控 Promise 让第一请求最后完成。`manual file failure preserves siblings` 和 `empty garment can be replenished` 覆盖只读、逐文件失败、删除确认和删空。
```js
assert.equal(calls.includes("workbench_overview"), false)
assert.equal(view.state.garments.page.rows[0].id, 22)
assert.deepEqual(states, ["waiting_cos", "failed", "waiting_cos"])
```
- [x] **2. 验红**。`ui` 应缺 `loadGarments` 或新模板。
- [x] **3. 实现列表和进度**。在「爆款图库」下新增「公司图库」，沿用现有资源包、表格与上下分页，展示源商品 ID / SKU、颜色、采集首图、服装参考图及总数和人工数、价格、上架日期、平台、标题、商品链接、销量、评价数、评分、视觉特征、状态、更新时间和操作。未知显示「未知」，保留 0。筛选或重置回首页，缩略图懒加载。列表与任务并发，不等待商品概览。按导航版本、公司、scope 和请求序号丢弃迟到响应。
- [x] **4. 实现管理交互**。「从商品链接采集」先预览再提交，实际选色和首图只在有回执时显示。活跃时每 5 秒刷新进度，无任务、离开或销毁时停止。支持验证、取消、重试、重采、查看上版。详情分「链接采集」「人工上传」，支持勾选预览、显示删除数量并确认、删空后显示「暂无可用图片」。多文件逐个传，版本变化时刷新核对后继续，不重放已成功项。失败行可单独处理。只读隐藏写操作。
- [x] **5. 验绿**。`ui` 全绿，切换返回不会串页，旧爆款入口无回归。若引用新 helper，同步 Node 用例中移除 import 后的依赖注入。
- [x] **6. 提交**。
```bash
git add "$U"/workbench{.js,_helpers.js,.xml,.scss} "$R"/tests/test_workbench_{actions,ui}.mjs
git commit -m "feat: manage company garments and collection progress in workbench"
```

## 第三段　混合选图、生成与质检

### Task 9: 选图预览、去重和目标色

**Files:** 新建 `$M/domain/garment_selection.py`、`$B/garment_generation.py`、`$T/test_garment_selection.py`，更新模型和测试登记。对照 `$B/generation_sources.py` 和 `$M/domain/variant_groups.py`。

**Interfaces:** `workbench_garment_preview(selection: dict) -> dict` 调用 `_garment_resolve(selection: dict) -> dict`，共用纯函数 `merge_sources(snapshot_rows: list[dict], garment_rows: list[dict]) -> list[dict]`。预览返回 `sources,targets,target_color,needs_anchor,anchor_ref,task_count,max_per_target,blockers`，无写入。

| selection 字段 | 类型与语义 |
|---|---|
| `case_id,snapshot_id,expected_revision,library_id` | 正整数。前两者为当前商品及快照，library 为一条爆款记录 |
| `indices` | 非空、不重复、从 0 起的构图下标，保持确认顺序 |
| `snapshot_ids` | 当前快照原图 artifact ID 整数数组，必传，空数组就是不选 |
| `garment` | null 或 `{id,version_id,line_ids}`，三者均必填，明细为非空、唯一的整数数组 |
| `anchor_ref` | null 或 `snapshot:<artifact_id>`、`garment:<line_id>`，只能指向本次已选同色图。确认时记录操作人 |

- [x] **1. 写失败测试**。`test_original_only_library_only_mixed`、`test_duplicate_anchor_remaps`、`test_unselected_missing_original`、`test_color_and_bounds` 覆盖无原图、两源同图、乱序、缺色、空选、12 和 101 张。
```python
assert [s["ref"] for s in merged] == ["snapshot:8", "garment:4"]
assert merged[0]["aliases"] == ["snapshot:8", "garment:3"]
assert preview["anchor_ref"] == "snapshot:8"
assert (preview12["max_per_target"], preview12["task_count"]) == (9, 2)
assert too_many["blockers"] and empty["blockers"]
```
- [x] **2. 验红**。`orm` 应缺预览或合并函数。
- [x] **3. 实现解析**。服务端校验两库、快照、版本、关联、角色和归档。仅校验被选原图，明确空选时不调用要求非空的 `snapshot_sources`。按快照原顺序接公司图库明细顺序，跨来源按摘要去重，保留全部别名和来源，依据映射到去重后的首项。候选和构图各最多 100 张，沿用任务大小限制，超过即提示精简。有效上限为 `min(9,去重候选数)`。
- [x] **4. 绑定颜色**。按 `$B/variant_workbench.py` 保存的 `variant_scope.variant_ids` 对照 case 成员，从已确认的 `variant_scope.label` 和可用的 `COLOR` 属性提取唯一目标色，冲突、未知时提示核对商品。不能把默认商品、标题关键词或背景当作颜色。公司图与商品色无法可靠判同或混色时要求显式选中同色依据，无法确认则阻止提交。确认指向一张图，不能覆盖商品色。实际观察发现依据不符在任务 11 拒绝。
- [x] **5. 验绿**。`orm` 全绿，预览前后任务、版本和 artifact 数量不变。
- [x] **6. 提交**。
```bash
git add "$M/domain/garment_selection.py" "$B"/{__init__,garment_generation}.py "$T"/{__init__,test_garment_selection}.py
git commit -m "feat: preview deduplicated garment references and target color"
```

### Task 10: 一次提交冻结一份计划，每张构图一个任务

**Files:** 修改 `$B/{garment_generation,library,workbench,optimization}.py`、两份权限文件、`$T/test_library.py`。新增 `$T/test_garment_generation.py` 并登记。

**Interfaces:** `workbench_garment_generate(selection: dict, request_key: str) -> dict` 返回 `{generation_plan_id,task_ids,target_count}`。原 `workbench_library_generate(case_id, library_id, indices, source_artifact_ids, expected_revision=None)` 保留。新增 `garment.request`，唯一 `(company_id,request_key)`，保存 `case_id,actor_id,request_hash,plan_id,response`。

- [x] **1. 写失败测试**。`test_two_plus_three_for_four`、`test_repeat_after_edit`、`test_reject_forged_inputs` 覆盖并发重复提交、版本过期、伪造外部明细、归档构图、篡改摘要、客户端伪造计划、后续删除和旧版生成。
```python
assert first == replay and len(set(first["task_ids"])) == 4
assert all(t.payload["source_artifact_ids"] == frozen_ids for t in tasks)
assert len(frozen_ids) == 5 and all(a.case_id == case for a in inputs)
assert set(map(str, foreign_artifact_ids)).isdisjoint(frozen_ids)
assert not created_after_conflict
```
- [x] **2. 验红**。`orm` 应缺新版生成方法。
- [x] **3. 冻结输入**。校验权限并按 UUID 查重，锁目标 case、爆款记录、公司图库主行后重读快照与版本，复用任务 9 解析。逐项复验 MIME、原始字节、SHA-256、授权及可用状态。原图复用当前 case artifact，公司图用 `artifact._append` 复制到目标 case 并复用 COS 流程，爆款图沿用 `_library_image` 和现有构图克隆。将共用克隆步骤抽成 `_clone_library_targets(case, library, indices) -> list`。任一步失败整笔回滚。
- [x] **4. 建计划和任务**。保留 `schema_version="1"`、`operation="garment_swap"`、原有计划字段和 `bounded` 摘要。新计划额外存 `selection_version=2`、`source_manifest`、`target_digests`、`target_color`、`anchor_artifact_id`、`actor_id`。清单逐图含目标 case 内 ID、摘要、顺序、别名和每个来源的原 artifact、快照或图库/版本/明细 ID。映射依据为目标 case 的字符串 ID。按构图顺序创建 `image.generate`，任务输入字段沿用 `domain/contracts.py`。请求记录、计划及任务同事务写入。
- [x] **5. 封闭旁路**。新版计划只接受内部关联到 `garment.request` 的真实计划。`workbench_task` 和 task.create 校验计划、快照、输入顺序和构图归属，拒绝用通用 RPC 伪造或重复建批。沿用原授权重试路径。公司图副本不得当作目标构图、生成结果或可发布成品，保留 `_validate_image_plan_proposal` 核验。
- [x] **6. 验绿**。`orm` 全绿，旧方法仍取快照全图，新方法空选绝不补图，任一失败无半批任务。
- [x] **7. 提交**。
```bash
git add "$B"/{garment_generation,library,workbench,optimization}.py "$M"/security/{security.xml,ir.model.access.csv} "$T"/{__init__,test_library,test_garment_generation}.py
git commit -m "feat: freeze mixed garment inputs and create idempotent target tasks"
```

### Task 11: 按构图选择实际输入并约束生成和质检

**Files:** 修改 `$W/{handlers,host_session,image_host,outfit_plan,color_guard,outfit_quality}.py`、`$B/{library,workbench}.py`、`$M/domain/contracts.py`、`$T/test_garment_generation.py`。新增 `$W/tests/test_garment_host.py`。

**Interfaces:** `prepare(client, claim) -> dict` 读取冻结计划。`validate_and_render(plan, source_ids, digests, inventory=None, tentative=False, *, selection=None)` 保持返回二元组。新增 `validate_garment_colors(selection: dict, plan: dict) -> None`、`validate_garment_usage(selection: dict, usage: dict, target_id: str) -> None`，分别位于 `color_guard.py` 和 `contracts.py`。

- [x] **1. 写失败测试**。`test_twelve_sources_two_angles` 勾选 12 张，依据排第 12，前后两张构图取不同主图。`test_white_back_black_target`、`test_no_usable_source`、`test_resume_binds_actual_inputs` 覆盖未选图缺失、尺码表、错误颜色、重试和人工复核。Odoo 增 `test_usage_tamper_and_wrong_color`。
```python
assert "unselected" not in fetched
assert front[0] != back[0]
for used in (front, back):
    assert 1 <= len(used) <= 9 and set(used) <= set(chosen) and chosen[11] in used
assert usage["target_color"] == "black"
assert "wrong_color" in defects and not accepted
assert resumed["selected_reference_ids"] == usage["selected_reference_ids"]
```
- [x] **2. 验红**。`worker test_garment_host` 应暴露额外读取快照原图或未绑定目标色。`orm` 应暴露伪造证据未被阻止。
- [x] **3. 收窄取图**。`handlers.prepare` 对生成先取一次计划，确认归属、计划摘要、快照、任务候选顺序及目标。新版仅装载候选和当前构图，校验实际字节摘要，清除传给宿主的未选图片路径和列表。商品事实、旧计划、旧跳过回执保持原契约。
- [x] **4. 逐图适配**。`image_host.run_one` 仅对新版替换现有忽略颜色元数据的提示，提供目标色与依据。`host_session._plan` 调用适配器，要求每张候选有观察、角度、用途或排除原因。复用原有构图角度、有效性、信息量和去重校验。依据存在则必须有效且在 1–9 张内，首位仍为最匹配角度。异色图可提供背面结构，禁止其颜色事实覆盖目标色。无有效图或依据不可信时停止并提示重选，沿用待核色状态。宿主实际只接收目标构图及最终有序子集用于绘图。
- [x] **5. 固定质检依据**。每次尝试保存 `usage={generation_plan_id,target_artifact_id,selected_reference_ids,digests,excluded,target_color,anchor_artifact_id,roles}`。`excluded` 覆盖全部未用候选及原因。将 usage 纳入宿主计划摘要、重试上下文、`review_evidence.report`、结果 `visual_qc.report` 和工作台详情。核对与任务及候选摘要的绑定。内置 QC 和独立 QC 的 `review_image_ids` 使用构图、实际子集、候选图。区分计划全选集和本次实际用图，恢复同次尝试沿用原顺序，另一次尝试仍限原集合和目标色。
- [x] **6. 阻止错误通过**。`color_material` 明确比对目标服装和同色依据。白色背图引起白色成图时记录 `wrong_color`，修正提示仍指定黑色。失败或未知不得自动通过，明确错色不得标为通过。对比优选、人工复核和服务端完成均检查同一绑定，保留原有人工决策审计和发布确认。旧计划不要求新增字段。
- [x] **7. 验绿**。`worker test_garment_host test_image_input_types test_outfit_plan test_outfit_quality test_host_session test_image_review_slots test_image_host_runner && orm` 全绿。核对实际传入文件顺序和质检清单。
- [x] **8. 提交**。
```bash
git add "$W"/{handlers,host_session,image_host,outfit_plan,color_guard,outfit_quality}.py "$W/tests/test_garment_host.py" "$B"/{library,workbench}.py "$M/domain/contracts.py" "$T/test_garment_generation.py"
git commit -m "feat: bind per-composition references and target color through image QC"
```

### Task 12: 图片与质检混合选图窗口

**Files:** 修改 `$U/workbench{.js,_helpers.js,.xml,.scss}`、`$R/tests/test_workbench_{actions,ui}.mjs`、`$T/test_workbench_browser.py`。

**Interfaces:** `openGarmentPicker()`、`confirmGarmentPicker()`、`cancelGarmentPicker()`、`buildGarmentSelection() -> object`、`previewGarmentSelection()`、`submitGarmentGeneration()`。复用任务 8 的 `picker` 分页状态和任务 9–10 的输入输出。

- [x] **1. 写失败测试**。`switch and cancel retain confirmed selection`、`empty selection stays empty`、`double click keeps request key`、`test_mixed_reference_dialog` 依次模拟切色取消、换商品迟到响应、清空原图、仅公司图、12 张多选、异色核对和双击。
```js
assert.deepEqual(afterCancel, confirmed)
assert.deepEqual(companyOnly.snapshot_ids, [])
assert.equal(preview.task_count, 4)
assert.equal(new Set(sentKeys).size, 1)
```
- [x] **2. 验红**。`ui` 应缺混合选图方法，`orm --http --browser` 应找不到新入口。
- [x] **3. 实现选择**。保留「从爆款图库选择换装目标」。将原自动全选提示改成当前原图默认全选，支持单选、全选、清空、预览。无原图也显示「从公司图库选择」。区分暂存与已确认选择，换色先提示，确认后只替换公司图。取消恢复旧选择。切换商品、快照、公司或弹窗后丢弃旧响应。
- [x] **4. 实现提交与回看**。展示两种来源、颜色、张数、去重预览、构图顺序、任务数、每图上限和依据标记。未确认、无有效输入或版本过期时显示具体原因。提交期间禁重复操作，网络结果未知复用 UUID，编辑选择后更换 UUID。任务卡片显示实际用图、排除原因和颜色核对结果。开关关闭时保留旧入口和旧参数。
- [x] **5. 验绿**。`ui && orm --http --browser` 全绿，实际浏览器验证首条记录、末页、混合弹窗、取消恢复及旧生成路径。
- [x] **6. 提交**。
```bash
git add "$U"/workbench{.js,_helpers.js,.xml,.scss} "$R"/tests/test_workbench_{actions,ui}.mjs "$T/test_workbench_browser.py"
git commit -m "feat: choose product and company references in image workbench"
```

### Task 13: 隔离环境验收和回退演练

**Files:** 新建 `$T/test_garment_flow.py`、`$R/docs/company-garment-library.md`，修改 `$T/__init__.py`。

**Interfaces:** 仅经各阶段正式接口走完采集、核验、选图、生成、质检和关闭开关。离线固定回执与模拟上传代替外部请求，保留可复核的匿名验收记录。

- [x] **1. 写场景测试**。`test_rollout_disabled_mid_collection` 和 `test_history_survives_replacement` 在有等待中批次时关闭开关，重启消费者，重新采集后打开历史任务。通过暂时停用完成检查进程注入故障。
```python
assert not capabilities["enabled"]
assert finished.garment_id and not finished.library_id
assert old_plan.digest == saved_digest and old_task.payload == frozen_payload
assert published_count == 0
```
- [x] **2. 验红**。`orm` 的故障注入场景应显示等待中的任务尚未完成，记录观测到的状态。
- [x] **3. 完成演练**。用新事务恢复任务 6 消费者并验证结果，在运维文档写明下方部署步骤、基线、失败条件、回退和每项实测结果。故障场景保留“恢复前等待、恢复后只完成一次”两个断言。
- [x] **4. 执行回归**。各命令须退出 0，具名用例确实运行，无新增失败或跳过。检查 SQL 增量、缩略图请求数、列表响应体和冷/热耗时。模拟测试不得声称验证过真实平台、真实 COS 或实际模型成图。
```bash
set -e
orm --http --browser
ui
worker test_garment_color test_garment_collect test_garment_host test_detail_link_receipt test_direct_gallery test_image_input_types test_image_adaptation test_outfit_plan test_outfit_quality test_host_session test_image_host_runner test_image_review_slots test_interactive_dispatcher
"$PY" -m unittest discover -s "$R/tests" -p test_detail_link_browser.py -v
"$PY" -m unittest discover -s "$D/cos" -p 'test_*.py' -v
git diff --check
```
- [x] **5. 提交**。
```bash
git add "$T"/{__init__,test_garment_flow}.py "$R/docs/company-garment-library.md"
git commit -m "test: exercise garment rollout rollback and frozen generation history"
```

## 发布手册草案

以下仅供实现并验收后的发布窗口使用。计划编写阶段不运行。新开 Shell，在 Mac 运行目录使用已评审提交，不从开发工作树启动正式进程。

1. **准备**。先核对运行分支、待合入提交、最近可恢复备份、COS 路由和队列健康。保留旧版本号与服务列表。核实 `launchctl` 中 Web、详情采集、图片 worker 的工作目录、plist 路径和安装状态，若与下列标签不符则先校正清单。暂停新提交，等待正在进行的生成、上传、采集以及其他写任务完成。核实无未解决的外部请求，避免重复调用。
```bash
cd /Users/hugo_1/Workspace/PythonProject/odoo
export PYTHONPATH="$PWD/deploy/mercado"
gui="gui/$(id -u)"
agents="$HOME/Library/LaunchAgents"
git status --short --branch
git log -1 --oneline
launchctl list | grep -E 'local.odoo.(mercado|optimization-|cos-upload|garment-finalize)'
.venv/bin/python -m optimization_worker.db_target
```
2. **升级兼容读取方**。首次部署保持开关默认关闭，已部署过先用下方函数关闭。确认运行工作树干净，先在同一 Shell 定义步骤 4 的开关函数。设置 `RELEASE_SHA` 为已验收的完整提交号。按已核实的服务清单停止旧消费者与 Web，保留数据库隧道和 COS 上传进程。若无法快进或升级失败，停止开放入口，按失败位置恢复。禁止用旧采集器读取新目的任务。
```bash
set -e
: "${RELEASE_SHA:?缺少验收提交}"
test "$(git rev-parse --verify "$RELEASE_SHA^{commit}")" = "$RELEASE_SHA"
.venv/bin/python -m optimization_worker.db_target
test "$(git branch --show-current)" = 19.0
test -z "$(git status --porcelain)"
git merge-base --is-ancestor HEAD "$RELEASE_SHA"
for label in local.odoo.optimization-detail-link local.odoo.optimization-image-worker local.odoo.mercado; do
    test -f "$agents/$label.plist"
    launchctl print "$gui/$label" >/dev/null
done
for label in local.odoo.optimization-detail-link local.odoo.optimization-image-worker local.odoo.mercado; do
    launchctl bootout "$gui/$label"
done
git merge --ff-only "$RELEASE_SHA"
.venv/bin/python -m optimization_worker.db_target
.venv/bin/python odoo-bin -c .local/odoo.conf -d mercado -u meli_optimization --stop-after-init --no-http --max-cron-threads=0
```
3. **启动与核验**。重新加载两套 Chrome 扩展并核对版本和选色回执。先启动兼容的 Web、完成检查器、图片工作进程和采集器，检查新 PID、工作目录、错误日志及旧入口。COS 队列不畅或进程版本混用时保持关闭。
```bash
launchctl bootstrap "$gui" "$agents/local.odoo.mercado.plist"
curl --retry 10 --retry-connrefused --retry-delay 3 -fsS --max-time 10 http://127.0.0.1:8069/web/health
.venv/bin/python deploy/mercado/scripts/install_garment_finalize.py
launchctl bootstrap "$gui" "$agents/local.odoo.optimization-image-worker.plist"
launchctl bootstrap "$gui" "$agents/local.odoo.optimization-detail-link.plist"
launchctl list | grep -E 'local.odoo.(mercado|optimization-|cos-upload|garment-finalize)'
```
4. **开关与验收**。以下仅定义命令。核验通过后执行 `set_garment_entry 1`。公司 1 用可控样本逐站核对选色，上传一张人工图并确认 COS 关联，重采后检查保留，验证只读和第二公司权限。用黑色目标、白色背图及一张已核对的同色依据生成正背两张，人工对比颜色及质检证据。确认图库列表只请求缩略图，无新增爆款记录，不发布。记录每个步骤实际结果。
```bash
set_garment_entry() {
    case "$1" in 0|1) ;; *) return 2 ;; esac
    GARMENT_ENTRY="$1" .venv/bin/python odoo-bin shell -c .local/odoo.conf -d mercado --no-http --max-cron-threads=0 <<'PY'
import os
from odoo.tools import config
from optimization_worker.db_target import check_cursor
check_cursor(env.cr, config)
params = env['ir.config_parameter'].sudo()
params.set_param('garment.enabled', os.environ['GARMENT_ENTRY'])
env.cr.commit()
print('garment.enabled', params.get_param('garment.enabled'))
PY
}
```
5. **回退**。任一串色、串库、越权、错误通过、旧版本丢失、重复生成或等待异常时执行 `set_garment_entry 0`，刷新确认新入口与提交关闭。保留兼容读取、历史任务、明细、COS 对象和队列。收尾有把握的任务，异常批次暂停或按任务取消。升级前失败只恢复已停止且原本运行的服务。升级后保留兼容版本修复，禁止降级消费者、清表或覆盖正式库。复核旧爆款链路和待处理数量再恢复日常使用。

## 验收索引

| 设计验收项 | 主要证据 |
|---|---|
| 三平台、只采选中色、旧入口隔离 | 1、2、4 的固定样本与回执，13 的新旧入口检查 |
| 人工增删、8＋3、并发和恢复 | 3、5、6 的双游标、断点、取消与 COS 关联断言 |
| 列表和预览 | 7 的 SQL 差值、8 和 12 的浏览器页码及资源请求 |
| 混合来源、版本冻结、12 选至多 9 | 9–12 的计划、宿主输入、任务数和复核证据 |
| 目标色与错色拦截 | 11 的错误样本、发布窗口的真实正背面对照 |
| 关闭入口与历史兼容 | 13 的故障注入、关停后旧计划及未完成任务检查 |

## 开发决策与验证边界

本次开发使用隔离工作树。下表按实施顺序记录关键选择及其代价。操作步骤和实测范围见[验收与发布手册](../../../deploy/mercado/docs/company-garment-library.md)。

| 实施选择 | 原因和代价 |
|---|---|
| 仅接收明确选色或有单色证明的链接 | 防止把默认颜色误当作指定色。平台隐藏信息时，即使人工可以辨认，也需要补充带选色证据的链接。 |
| 分阶段用合成数据和模拟 COS 测试，最后联测 | 避免写入业务库和真实对象。模拟数据与真实页面和云服务可能有差异。 |
| 测试使用真实接口和断言，必要时同步修改相邻调用方 | 计划中的示例断言省略了夹具。涉及的代码范围比初始文件清单更广，需要整分支回归。 |
| 人工提交时校验版本，上传完成时合并最新人工图 | 避免重采覆盖人工编辑。版本冲突时需刷新重新核对。 |
| 开发阶段保持正式入口关闭 | 正式库、真实采集、COS 和实际成图效果需要发布窗口另行核验。 |
| 按任务分别实施、独立复审，使用当前会话默认模型 | 有利于发现跨步骤问题，代价是更多审查时间和计算开销。 |
| 保留浏览器已有转发代码，通过真实点击验证回执 | 避免对两个扩展重复改造。实际安装的扩展还需更新，并核对浏览器权限和真实页面。 |
| 通过拦截 HTTP 与外部进程验证删除无远端副作用 | 当前 Odoo 没有独立的 COS 删除接口。未来增加其他存储通道时应补测。 |
| 页面读取与异步入库共用选色校验 | 避免两次校验口径不一致。更改解析规则时需同时回归待处理批次。 |
| 新图库媒体预览增加当前公司检查 | 防止多公司用户切换后看到上一家公司的图库。跨公司预览检查可能增加查询。 |
| 用有效的旧计划替代测试中不存在的引用，保留内部尺码表补做路径 | 防止通用接口绕过计划校验。旧版合法请求仍受支持，缺少真实关联的请求会被拒绝。 |

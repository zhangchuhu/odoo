# Mango 商品视频接入

首版仅支持一个 Mango 连接和 Odoo 公司 1。公司图库继续使用现有的 COS 图片存储。成片、封面和签名由 Mango 管理。Odoo 只保存交付引用、操作人、来源版本与成片元数据。

## 安装和启用

1. 使用现有 Odoo 19 部署配置和附加模块路径，确认公司 1 的公司图库已启用（系统参数 `garment.enabled=1`）。编辑操作还要求现有 `cos_direct` 模式与 COS 表就绪。先备份数据库，在维护窗口停止旧进程，用该部署的 Python 解释器执行 `odoo-bin -c /path/to/odoo.conf -d DATABASE -u meli_optimization --stop-after-init`。首次安装使用 `-i`。升级会注册视频表、唯一约束、只读权限和前端资源。
2. 将下列环境变量注入所有 Odoo HTTP 进程，重启并刷新工作台。通过 HTTPS 和限制来源的反向代理将五个 POST 路径指向指定数据库，保留 Authorization 请求头。不要把令牌写入前端、URL、日志或仓库。两个服务仅在本机联调时可用回环 HTTP。
3. 配置 Mango 后端的 `MANGO_ODOO_URL` 为此 Odoo 根地址，`MANGO_GALLERY_USERS` 为 Mango 用户 ID 到 Odoo 操作人 ID 的 JSON 映射，如 `{"42":17}`。使用同一连接令牌。每个用户绑定自己的操作身份。Mango 开启提交前，用只读用户检查列表、缩略图和生成拒绝，用编辑用户检查特定版本详情和取图，确认取址服务可用。
4. 回退时先关闭 Mango 新提交。保留已交付对象、引用表、凭证和取址服务，等待已有任务完成回写。清空 Odoo 操作人白名单可停用外部图库接口，已同步历史仍可由公司内有权限的工作台用户查看。

| Odoo 进程环境变量 | 值 |
| --- | --- |
| `MANGO_GALLERY_TOKEN` | 为本连接生成的独立高熵随机令牌，双方同步轮换。缺失时拒绝调用 |
| `MANGO_GALLERY_ACTORS` | 允许被 Mango 绑定的 Odoo 用户数字 ID，逗号分隔。缺省为空。拒绝超级用户和停用账号。用户须属于公司 1，具备 Optimization Worker 读取权限，回写和生成校验另需 Optimization Editor |
| `MANGO_SERVICE_URL` | Mango 后端根地址，供 Odoo 按需调用 `/api/product-video/resolve`，无需追加 `/api` |

## 接口和回放

所有接口使用 POST JSON，头部携带 `Authorization: Bearer <MANGO_GALLERY_TOKEN>`。请求体都要包含 `company_id: 1` 和整数 `actor_id`。成功响应直接返回 JSON 或图片字节。凭证错误返回 401，越权 403，版本、图片归属或交付冲突 409，格式错误 400。

| 路径 | 其他请求字段 | 结果 |
| --- | --- | --- |
| `/mango/gallery/list` | `filters` 含 `query`、`platform`，`page` 从 0 开始 | 公司图库分页及 `can_edit`，封面用 `cover_id` |
| `/mango/gallery/detail` | `garment_id`、`version_id`、`write` | 仅当前版本，含原图 ID、缩略图 ID、SHA-256、商品信息、`can_edit`。提交时使用 `write=true` |
| `/mango/gallery/image` | `garment_id`、`version_id`、`artifact_id`、`thumbnail` | 缩略图传行的 `thumb_id` 或列表封面，原图传行的 `artifact_id`。允许按已锁定旧版本读取。冷缓存 COS 读取可能需要 35 秒 |
| `/mango/gallery/check-delivery` | `garment_id`、`version_id` | 校验操作人当前的编辑权限和版本归属，允许历史版本。成功返回 `{"ok":true}`，不写入数据 |
| `/mango/gallery/deliver` | `garment_id`、`version_id`、`delivery_id`、`metadata` | 再次校验编辑权限和版本归属，保存交付引用。首次交付和相同请求重试均返回 `{"ok":true}` |

交付元数据须包含 `project_id`、`task_id`、`skill_id`、`duration`（秒）、`width`、`height`、`sha256`（小写十六进制）、`generated_at`（ISO 8601 时间）、`source`（`automatic` 或 `manual`）和 `sync_order`（Mango 首次请求同步该成片时的 Unix 时间戳，单位为微秒，取值为 64 位有符号正整数）。重试须沿用同一交付 ID 和全部元数据，包括 `sync_order`。

工作台按 `sync_order` 降序展示，时间相同时按 Odoo 交付记录 ID 降序展示。第一条为默认视频，较早发起的同步即使晚到也不会替换它。升级前缺少同步时间的记录排在新交付之后，保留原有顺序。原图重采保留历史与版本关联。

工作台点击预览或下载时重新校验当前用户、公司和图库归属，再通过同一令牌 POST `company_id`、`delivery_id` 到 Mango 的取址接口。下载另带 `download: true`，由 Mango 将附件响应头签入短期地址。返回值为 `url` 和可选 `cover_url`。链接过期请重新点击。取址失败不会改变默认视频或触发生成。

# 爆款图库款式识别

升级 meli_optimization 增加独立的 style_review 字段。冻结的采集数据和 result_hash 保持原值。系统参数 meli_optimization.library_style_companies 填写允许自动识别的公司 ID，以逗号分隔。空值暂停自动识别。人工操作要求当前公司的编辑权限。

在现有图片服务主机的 Odoo 根目录，用相同的图片观察服务环境和受保护的 Odoo 配置定期运行以下命令。COMPANY_ID 对应已启用的公司，START_ID 固定为启用前该公司图库的最大 ID，用于兼容尚未重启的旧采集进程。每次最多处理十组。不要为回填单个商品把起点设为零。

```sh
PYTHONPATH=deploy/mercado .venv/bin/python -m optimization_worker.library_style_worker --company "$COMPANY_ID" --after-id "$START_ID"
```

按图组抽取最多五张已校验的归档图。首轮不明确时再看其余角度。服务异常按退避时间重试，最长六小时。视觉不确定、无法归类或证据冲突的图组保留待确认。编辑在爆款图库通过“修改款式”保存选择。每次保存核对图组版本并记录操作人、时间与分类。历史人工结果不被自动任务覆盖。新结果参与图库筛选和巡检同类匹配，不改变已经生成或发布的方案。

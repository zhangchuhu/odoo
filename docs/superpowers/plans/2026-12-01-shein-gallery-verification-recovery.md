# SHEIN 图库验证后的断点恢复实施计划

**目标**为 #329 类任务提供可靠的等待和恢复。原商品的图库仍被拦截时，Codex 启动次数为零。收到有效放行证据后，从原图库检查点恢复一次。

**范围**为 SHEIN US 的图库等待、回执和派发。复用 JavaScript 扩展、Native Messaging、Python 宿主及现有 SQLite 检查点。本轮用模拟页面和本地服务测试，真实 SHEIN 页面联调留到后续。

## 一、扩展只读核验当前图库

- [ ] 在 `tests/shein_verification_watcher.test.cjs` 加入 #329 的回归场景。商品标题和 ID 可读取，但放大图库仍被遮挡或未打开。断言不发 `home_verification_observed`。再模拟放大图库已显示一张加载完成的图片，断言回传一次。先跑测试，确认旧实现会误判。
- [ ] 修改 `shein_extension/verification_watcher.js`，为 `gallery` 单设分支。用 `COLLECTOR_VISIBLE_GALLERY` 读取原绑定标签的图库。检查标签、窗口、会话、任务、商品 ID、当前 URL 及是否有待完成的导航。在读图前后检查页面阻塞状态。等待放大图库的检查点要求 `sourceArea === 'viewer'`，并要求有可见、已加载、具有非零原始尺寸的商品图。需要时在 `content.js` 和 `gallery_visible.js` 补充只读检查，区分可见原图与缩略图、视频和预加载图片。
- [ ] 保留现有扩展定时器，每 30 秒只读检查一次。定时与立即检查并发时，对同一观察串行执行。Chrome 重启后旧会话不能发出放行回执，应在经核验的原任务标签重新连接后登记观察。页面打不开、身份不符、图片未加载或验证仍在时继续等待。
- [ ] 验证搜索和详情观察继续沿用各自原有条件。

## 二、宿主核验并保存放行凭证

- [ ] 在 `tests/test_home_verification_watch.py` 和 `tests/test_native_collector_host.py` 测试旧版详情型回执、错误商品或窗口、浏览器换会话、过期观察、图库步骤变更和已消费事件的重放，全部保持等待。
- [ ] 更新 `native_collector_host.py`、`home_verification_watch.py` 和 `home_resume_policy.py`。签发观察时从现有检查点获取任务、快照、请求、货品、图库步骤及当前确认的图片进度，生成稳定的检查点摘要。记录浏览器绑定和观察编号。放行回传包含协议版本、图库区域、已加载图片的观察结果及检查点摘要。宿主核对当前等待状态和原绑定后才持久化 `ready`。旧版仅有 URL、商品 ID 和 `blocked:false` 的 SHEIN 图库回执不得触发恢复。旧的等待记录保留检查点，连接新版扩展后重新登记观察。
- [ ] 在现有诊断中记录时间、任务、候选、图库步骤和固定错误码，例如 `gallery_still_blocked`、`gallery_not_readable`、`gallery_clearance_verified`、`gallery_resume_duplicate`。重复的等待诊断限频，日志不保存图片内容、Cookie 或完整原图 URL。

## 三、Worker 按原检查点恢复并去重

- [ ] 在 `tests/test_archived_recovery.py` 加入模拟恢复测试。覆盖等待期间多个 Worker 周期、同一放行回执重发、重新登记观察，以及在恢复请求提交前、提交成功但响应丢失、收到响应后尚未消费回执三处重启。
- [ ] 修改 `archived_recovery.py`。SHEIN 图库只接受 `stage=gallery` 的新版放行凭证。沿用 Worker 的锁、恢复意图和对原请求的查询能力。在调用恢复前持久化恢复意图，恢复标识由公司、原任务、快照、当前候选及图库步骤和已确认进度组成，再关联本次有效放行事件。观察编号变化和租约更新不能单独产生新派发。重启时先用原意图对账，复用已经恢复的请求；若尚未恢复，继续原意图。确认恢复后消费放行凭证。
- [ ] 同一业务检查点在没有新进度时最多自动恢复一次；再次阻塞后保留检查点，等待人工复核。推进到新的图库检查点后，下一次自动恢复仍须取得该检查点的放行凭证。原图入库继续使用现有上传回执，结果未知时先查原回执。

## 四、本地验收

在仓库根目录运行扩展测试。

```sh
node --test deploy/mercado/optimization_worker/tests/{shein_verification_watcher,home_verification_watcher,gallery_inspect,gallery_capture,gallery_download}.test.cjs
```

用安装了项目依赖的 Python 运行宿主专项测试。

```sh
cd deploy/mercado
python -m unittest optimization_worker.tests.test_home_verification_watch \
  optimization_worker.tests.test_native_collector_host \
  optimization_worker.tests.test_archived_recovery \
  optimization_worker.tests.test_home_verified_recovery \
  optimization_worker.tests.test_shein_home_sales
```

| 场景 | 验收结果 |
|---|---|
| 商品详情可读，图库验证码仍在 | 扩展可继续只读检查，新增 Codex 会话为 0 |
| 放大图库未打开、图片未加载或切错标签 | 保持等待，给出对应诊断，新增会话为 0 |
| 同一候选的目标图库确认可读 | 接受回执一次，恢复原任务一次，从原检查点继续 |
| 同一回执重放、Chrome 换会话或服务重启 | 无重复派发、无重复入库。有效原意图可以继续 |
| 已恢复的同一步又遇到验证且没有新入库 | 保持等待人工复核，模拟中不进入循环 |
| 正常 SHEIN 采集、搜索和详情恢复、Mercado Libre | 原有回归通过 |

部署时先更新宿主，使旧版回执失效，然后在浏览器空闲时重载新版 SHEIN 扩展。部署后核对服务版本和等待行为。真实页面识别和放行效果留到后续联调。

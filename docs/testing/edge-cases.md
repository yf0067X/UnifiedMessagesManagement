# 异常与边界测试记录（QA-02）

> 对应任务：QA-02。记录各类故障注入方式、对应单测用例与期望行为。单测基线：`python -m unittest discover -s tests`，本地 166 用例全绿。
> 故障在单测内通过 `unittest.mock` 替换适配器的静态发送方法或服务时钟，不打真实平台；可重复执行，无外部依赖。

## 故障注入矩阵

| 故障类型 | 注入方式 | 对应用例 | 期望行为 / 现状 |
|---|---|---|---|
| 重复 Webhook 回调 | 同一 `platform + external_msg_id` 二次入站 | `tests/test_store.py::test_log_duplicate_records_trace_and_count`、`tests/test_contracts.py::test_duplicate_allowed_across_platforms` | 首条入库；重复只记 trace、`rejected_duplicates` 计数 +1，不重复建单；跨平台允许相同外部 ID |
| 429 / 出站失败退避 | 回复请求带 `simulate_failure`，前两次失败第三次成功 | `tests/test_dead_letter.py::test_simulate_failure_recovers_after_retry` | 按 `RETRY_BASE_DELAY` 指数退避（0.5s → 1.0s），重试救回后状态 `replied`，trace 含 `send_retry` |
| 重试打满进死信 | `simulate_dead`，每次都失败 | `tests/test_dead_letter.py::test_simulate_dead_exhausts_retries_into_dead` | 退避 `RETRY_MAX_TIMES-1` 次后转 `send_failed` → `dead`，返回带错误信息；死信不可再次回复（409） |
| Token 过期（飞书 401） | 伪造首条返回 `code=401 token invalid`，再换 token 成功 | `tests/test_token_refresh.py::FeishuTokenRefreshTest::test_401_triggers_refresh_and_retry_once` | 立即刷新令牌，重发使用新 token，不复用缓存；只重发一次 |
| Token 失效（钉钉旧版 40014 / 新版 401） | 伪造 errcode 40014 或 HTTP 401 | `tests/test_token_refresh.py::DingTalkTokenRefreshTest::test_old_api_token_invalid_retries_once`、`test_robot_single_401_refreshes_app_token` | 换 app token / access token 后重发；业务错误（非 token）不多打 |
| 未授权访问（未签名 webhook） | 默认配置下发未签名回调 | `tests/test_app_api.py::test_unsigned_webhook_rejected_by_default` | 返回 403；仅显式开启 `UMM_ALLOW_UNSIGNED_WEBHOOK=1` 的 mock 演示模式放行 |
| 非法状态流转 | 已入库消息直接跳到已确认 | `tests/test_app_api.py::test_illegal_transition_returns_409`、`tests/test_dead_letter.py::test_dead_message_cannot_be_replied_again` | 状态机拒绝，返回 409，不抛 500 |
| 未知资源 | 对不存在的消息 ID 详情 / 回复 | `tests/test_app_api.py::test_display_unknown_message_returns_404`、`test_reply_to_unknown_message_returns_404` | 返回 404，不崩 |
| 参数校验 | 未知平台、缺收件人、缺文本、越界 count | `tests/test_app_api.py` 各 `400` 用例 | 返回 400 与中文说明，不进入入库/出站 |
| 解析失败堆积上限 | 超限消息拒收 | `tests/test_app_api.py::test_overflow_is_rejected` | 达 `UMM_PARSE_FAILED_LIMIT` 后拒收 |

## 超时与限流的配置层约束

- 平台 HTTP 调用统一 10s 超时（`adapters/*.py` 的 `urlopen(..., timeout=10)`）；SQLite 连接 15s 超时（`core/store.py`）。
- 限流退避参数集中在 `config.py`：`RETRY_BASE_DELAY=0.5`、`RETRY_MAX_TIMES=5`，指数增长，可在 `.env` 调整。

## 尚待补充的故障注入

- **网络超时 / 连接异常**：当前单测未对 `urllib` 的 `URLError` / `socket.timeout` 做专门断言；适配器捕获后应归入 `send_failed` 走重试。后续补一条注入超时异常的用例钉住该路径。
- **平台侧真实 429 响应码**：退避逻辑已在服务层验证，适配器直接识别平台 429 报文的用例待补。

## 复现命令

```bash
python -m unittest discover -s tests
```

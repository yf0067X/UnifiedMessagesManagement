# 消息状态机

对应任务：DS-03。唯一事实来源是 `config.STATUS_FLOW`，`core/state_machine.py` 是执行者；本文是它的可读版本，两者不一致时以代码为准。

## 图

```
                    ┌──────────────┐
     事件到达 ─────▶ │   received   │
                    └──────┬───────┘
            验签/解析失败    │  解析入库成功
              ┌────────────┴────────────┐
              ▼                         ▼
      ┌──────────────┐          ┌──────────────┐
      │ parse_failed │          │    stored    │
      └───┬──────┬───┘          └──────┬───────┘
   人工修复│      │放弃                 │ 打开详情
          ▼      ▼                     ▼
   ┌────────┐ ┌──────┐          ┌──────────────┐
   │ stored │ │ dead │          │  displayed   │
   └────────┘ └──────┘          └──────┬───────┘
                                       │ 点「标记已处理」
                                       ▼
                                ┌──────────────┐
                                │  processed   │
                                └──────┬───────┘
                                       │ 发送回复
                                       ▼
                                ┌──────────────┐
                                │  replying    │
                                └───┬──────┬───┘
                          平台受理   │      │ 重试耗尽
                                    ▼      ▼
                            ┌──────────┐ ┌──────────────┐
                            │ replied  │ │ send_failed  │
                            └────┬─────┘ └──────┬───────┘
                        收到回执 │              │ 转人工 / 重试
                                ▼              ▼
                          ┌──────────┐    ┌──────────┐
                          │confirmed │    │   dead   │
                          └──────────┘    └──────────┘
```

`received` 还可以直接进 `ignored`（判定为噪音，比如机器人自己的回声）；`send_failed` 允许回到 `replying` 重新发送。

## 流转表

| 从 | 到 | 触发 | 执行者 | 副作用 |
|---|---|---|---|---|
| received | stored | 验签通过、格式校验通过、`INSERT` 成功 | `service.receive` | 写 `traces`，发 SSE `message`；`todo` 类型另写 `todos` 并发 SSE `todo` |
| received | parse_failed | `schema.validate` 不通过 | `service.receive` | 记失败原因，等待人工 |
| received | ignored | 命中忽略规则（回声、系统通知） | `service.receive` | 只记流水 |
| parse_failed | stored | 人工修正后重新处理 | 运营 | — |
| parse_failed | dead | 确认无法修复 | 运营 | 归档 |
| stored | displayed | `POST /api/messages/{id}/display` | 用户打开详情 | 前端自动调用 |
| displayed | processed | `POST /api/messages/{id}/process` | 用户点「标记已处理」 | — |
| processed | replying | `POST /api/messages/{id}/reply` 开始 | 服务 | 先置 `replying` 再调平台，避免并发重复发送 |
| replying | replied | 平台返回成功 | 服务 | 记平台消息 ID，发 SSE `sent` |
| replying | send_failed | 平台返回失败且重试耗尽 | 服务 | 记失败原因 |
| send_failed | replying | 人工重发 | 用户 | 重新走一遍发送 |
| send_failed | dead | 转人工补发或放弃 | 服务/运营 | 死信，不再自动重试 |
| replied | confirmed | `POST /api/messages/{id}/confirm` | 用户确认回执 | 发 SSE `confirmed` |

## 约束

1. **只有这 12 条边。** 其它任意组合都抛 `IllegalTransition`，接口层统一转 409 `ILLEGAL_TRANSITION`，消息状态不变。
2. **发送失败必须走两步。** `replying → dead` 是非法边，必须先到 `send_failed`。第一版曾直接跳 `dead`，结果抛异常后消息永远卡在「回复中」，这条约束是那次事故的直接产物。
3. **终态不可再动。** `confirmed`、`ignored`、`dead` 没有任何出边，`is_terminal()` 返回 `True`。要重新处理只能新建一条消息。
4. **版本号单调递增。** 每次 `store.transition` 把 `version` 加一，写入时带 `WHERE id = ? AND version = ?`，并发下第二个写入影响 0 行会抛错，防止状态被覆盖。
5. **每次流转都落一条 trace。** 详情页时间线直接读它，出问题能还原是哪一步断的。

## 重试策略

- 平台侧 401/403，或飞书错误码 40014/41001/42001（token 失效）：清缓存、强刷 token、**只重发一次**，再失败按普通失败处理。
- 其它业务错误（如参数非法、被踢出群）：不重试，直接 `send_failed`。
- 重试次数与间隔在 `service._send_with_retry`，总次数耗尽才判死信。

## 解析失败限额

`config.PARSE_FAILED_LIMIT`（默认 200）：`parse_failed` 积压超过阈值时新事件直接拒绝接收（返回 `rejected`），防止脏数据把库和界面塞满。清库（`/api/reset`）会一并清零。
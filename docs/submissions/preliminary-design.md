# 多应用平台统一消息管理 · 初赛设计文档（精简版）

> 对应任务：DS-07。本版面向初赛评审，聚焦业务闭环、系统架构、核心接口与关键表结构；完整论证与 ADR 见 `docs/design/`。
> 页数：9

## 1. 项目概述

面向飞书、钉钉、企业微信三类常见办公消息通道，提供**统一 Web 入口**完成「消息接收 → 展示 → 处理 → 回复 → 状态回流」的完整闭环，避免在多个 App 之间来回切换。系统支持赛题 A 的三个能力层次：

1. **层次 1 · 机器人单聊**：与各平台机器人一对一对话收发。
2. **层次 2 · 群聊**：把机器人/应用拉入群聊，读取群内消息并在群内回复。
3. **层次 3 · 通讯录人员**：按会话上下文回给发信人本人，亦可主动发起私聊。

## 2. 业务闭环

单条消息在系统内的状态流转与回流路径：

```
平台消息 ──webhook/Stream──▶ 入站校验(签名/去重) ──▶ 入库 received
                                                        │
                              列表/SSE 展示 ◀── 状态推送 displayed
                                                        │
                                          人工标记 process ──▶ replying
                                                        │
                                          适配器出站发送 reply ──▶ replied
                                                        │
                                          平台回执确认 ──▶ confirmed
        失败分支：send_failed ──指数退避重试──▶ 仍失败 ──▶ dead（死信归档）
```

- **接收**：飞书事件订阅回调、钉钉 Stream 长连接 / 自定义机器人 Outgoing、企业微信回调，统一进入 `webhook/{platform}` 入口。
- **入库**：按平台 + 平台消息 ID 做幂等去重，重复回调只记 trace、不重复建单。
- **展示**：Web 工作台三栏（统计筛选 / 消息流 / 详情回复），SSE 实时推送新消息与待办。
- **处理与回复**：在详情侧填写回复，服务层按会话上下文选收件人，经对应适配器出站。
- **状态回流**：出站结果、平台回执、重试轨迹写回 `traces`，前端时间线可见；已回复消息再次回复走 follow-up，不触发 409。

## 3. 系统架构

分层结构，平台差异收敛在适配器层，核心服务不感知具体平台：

```
┌────────────────────── Web 工作台（Flask 模板 + 原生 JS + SSE）──────────────────────┐
│  统计概览  │  会话/消息流  │  详情与回复  │  跨平台待办抽屉  │  /api/* REST + /api/stream │
└───────────────────────────────────────┬──────────────────────────────────────────────┘
                                         │ HTTP / SSE
┌───────────────────────────────────────┴──────────────────────────────────────────────┐
│                                  核心服务 core/service.py                                │
│  统一消息体组装 · 状态机校验 · 会话上下文 · 出站重试退避 · 待办聚合 · 幂等去重          │
├──────────────────────────────────────────────────────────────────────────────────────┤
│                                  存储 core/store.py（SQLite）                            │
│  messages · replies · traces · todos（conversations 为按平台+会话聚合的派生视图）       │
├──────────────────────────────────────────────────────────────────────────────────────┤
│                          适配器层 adapters/（统一 send 接口）                            │
│  feishu.py  │  dingtalk.py (+ dingtalk_stream)  │  wecom.py  │  mock_feed.py        │
└───────────────────────────────────────┬──────────────────────────────────────────────┘
                                         │ 平台开放接口 / Webhook
                          飞书 ｜ 钉钉 ｜ 企业微信
```

- **适配器隔离**：每个平台实现统一 `send(conversation, kind, content)` 与入站解析；新增平台只需补一个适配器，核心服务不动。
- **模式双轨**：`mock` 模式用内置模拟源出演示数据，无需任何平台凭证即可本地演示；`real` 模式走真实凭证与开放接口。
- **配置外部化**：凭证、开关、阈值全部来自环境变量 / `.env`，不入库、不进 Git。

## 4. 核心接口（OpenAPI 3.x）

接口契约见 `contracts/openapi.json`，统一消息体见 `contracts/message.schema.json`。主要端点：

| 方法 | 路径 | 用途 |
|---|---|---|
| POST | `/api/login` `/api/logout` | 会话登录 / 退出 |
| GET | `/api/overview` | 平台、状态、待办统计概览 |
| GET | `/api/messages` | 消息列表（平台/状态/筛选/分页截断） |
| GET | `/api/messages/{id}` | 单条消息详情与 trace 时间线 |
| POST | `/api/messages/{id}/display` | 打开详情标记已展示 |
| POST | `/api/messages/{id}/process` | 标记已处理，进入待回复 |
| POST | `/api/messages/{id}/reply` | 提交回复，出站并回流状态 |
| POST | `/api/messages/{id}/confirm` | 平台回执确认 |
| GET | `/api/conversations` | 聚合会话列表（含未读数、最近消息） |
| GET | `/api/conversations/thread` | 单会话消息串 |
| POST | `/api/conversations/reply` | 按会话上下文回复发信人 |
| POST | `/api/conversations/direct` | 主动向指定人员发起私聊 |
| GET/POST | `/api/todos` `/api/todos/{id}/done` | 跨平台待办列表与完成标记 |
| GET | `/api/stream` | SSE 实时推送 message / todo / pipeline 事件 |
| POST | `/webhook/{platform}` | 三平台统一入站回调（飞书/钉钉/企微） |
| GET | `/healthz` | 健康检查（模式、缺失凭证告警） |

入站统一消息体关键字段：`platform`、`conversation_id`、`conversation_type`(private/group)、`sender`、`text`、`message_type`、`external_msg_id`、`received_at`、`raw_payload`。

## 5. 关键表结构（SQLite DDL，见 `contracts/schema.sql`）

| 表 | 职责 | 主要字段 / 索引 |
|---|---|---|
| `messages` | 入库消息主表 | `id`、`platform`、`conversation_id`、`conversation_type`、`sender`、`text`、`message_type`、`state`、`external_msg_id`、`created_at`；索引 `idx_messages_created`、`idx_messages_platform`、`idx_messages_conv(platform, conversation_id, created_at)`；`(platform, external_msg_id)` 唯一约束幂等去重 |
| `replies` | 回复记录（会话续写依据） | `id`、`message_id`、`platform`、`conversation_id`、`content`、`platform_msg_id`、`created_at`；索引会话 |
| `traces` | 状态/出站轨迹审计 | `message_id`、`event`、`detail`、`created_at`；索引消息 |
| `todos` | 跨平台待办 | `id`、`platform`、`title`、`sender`、`due_at`、`state`(open/done)、`created_at`；索引 `(state, due_at)` |

> `conversations` 不建独立表：由 `messages` + `replies` 按 `(platform, conversation_id)` 聚合得到最近消息、未读数与对方信息，避免双写不一致。

## 6. 三平台能力与边界（实测口径）

| 能力 | 飞书 | 钉钉 | 企业微信 |
|---|---|---|---|
| 机器人单聊收发 | ✅ 已实测 | ✅ 已实测 | ✅ 应用单聊 |
| 群聊入站 | ✅ 内部群 / 外部群 | ✅ Stream 内部群；Outgoing 回调接入中 | ⚠️ 自建应用回调不收群聊，群方向仅 Webhook 出站 |
| 群聊出站 | ✅ 群内回复 | ✅ 群机器人 Webhook 出站 | ⚠️ 群机器人 Webhook 通知 |
| 外部协作 | ✅ 已开对外共享，外部群双向闭环实测通过 | 内部为主 | 外部客户群双向无官方 API |

> 个人微信无官方开放接口，不在本项目范围。

## 7. 非功能与可靠性

- **幂等**：入站按平台 + 外部消息 ID 去重；重复回调只留 trace。
- **重试与退避**：出站失败按指数退避重试（0.5s 起、最多 5 次），打满转入死信 `dead`，不无限重试。
- **凭证刷新**：收到 token 失效（401/403 / 40014）立即刷新令牌并重发一次，业务错误不重复打。
- **超时控制**：平台 HTTP 调用 10s 超时；SQLite 连接 15s 超时。
- **可观测**：`traces` 记录每步状态与异常；`/healthz` 暴露模式与缺失凭证；前端时间线可追溯。
- **可移植**：纯 Python + SQLite，无需外部数据库服务；提供 venv/gunicorn 与 Docker compose 两种部署形态。

## 8. 部署形态与下一步

- 本地 / 演示：`pip install -r requirements.txt` 后 `python app.py`，mock 模式开箱即用。
- 服务器：venv + gunicorn（gthread，适配 SSE 长连接）+ 反向代理；`data/` 卷持久化。
- 下一步：补齐异常边界测试记录、纯净环境部署演练、演示视频与决赛完整文档（见 `.harness/progress.md` 交接）。

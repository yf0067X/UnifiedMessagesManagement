# 多应用平台统一消息管理 · 决赛完整设计文档

> 对应任务：CL-03。在初赛精简版基础上补齐架构交互、接口、表结构、部署指南与 AI 集成说明；详细论证、ADR 与实测证据见 `docs/design/`、`docs/验收记录-功能测试.md`。
> 页数：14

## 1. 项目概述

面向飞书、钉钉、企业微信三类办公消息通道，在统一 Web 入口完成「接收 → 展示 → 处理 → 回复 → 状态回流」闭环，替代多 App 来回切换。按 A 赛题三层口径交付：

1. **层次 1 · 机器人单聊**：与各平台机器人一对一收发。
2. **层次 2 · 群聊**：应用/机器人入群，读取群内消息并群内回复。
3. **层次 3 · 通讯录人员**：沿会话上下文回复发信人本人，并可主动发起私聊。

个人微信无官方开放接口，不在范围；企微外部客户群双向无官方 API，已在能力边界中如实标注。

## 2. 业务闭环与状态流转

```
平台消息 ──webhook/Stream──▶ 入站校验(签名/去重) ──▶ 入库 received
                                                        │
                              列表 / SSE 展示 ◀── displayed
                                                        │
                                          标记 process ──▶ replying
                                                        │
                                          适配器出站 reply ──▶ replied
                                                        │
                                          平台回执确认 ──▶ confirmed
        失败：send_failed ──指数退避重试──▶ 仍失败 ──▶ dead（死信归档）
```

- **接收**：飞书事件订阅回调、钉钉 Stream 长连接 / Outgoing 回调、企微回调，统一汇入 `/webhook/{platform}`。
- **入库**：按 `(platform, external_msg_id)` 幂等去重，重复回调只记 trace。
- **展示**：三栏工作台 + SSE 实时推送新消息与待办。
- **处理回复**：详情侧回复，服务层按会话上下文选收件人，经对应适配器出站。
- **回流**：出站结果、平台回执、重试轨迹写 `traces`，前端时间线可见；已回复消息再次回复走 follow-up，不报 409。

## 3. 系统架构

```
┌──────────────────────── Web 工作台（Flask 模板 + 原生 JS + SSE）────────────────────────┐
│ 概览统计 │ 会话/消息流 │ 详情回复 │ 跨平台待办抽屉 │ /api/* REST ＋ /api/stream SSE     │
└──────────────────────────────────────┬─────────────────────────────────────────────────┘
                                        │ HTTP / SSE
┌──────────────────────────────────────┴─────────────────────────────────────────────────┐
│                              核心服务 core/service.py                                    │
│ 统一消息体组装 · 状态机校验 · 会话上下文 · 出站退避重试 · 待办聚合 · 幂等去重           │
├──────────────────────────────────────────────────────────────────────────────────────┤
│                              存储 core/store.py（SQLite）                                │
│  messages · replies · traces · todos（conversations 为聚合派生视图）                    │
├──────────────────────────────────────────────────────────────────────────────────────┤
│                       适配器层 adapters/（统一 send 接口）                               │
│  feishu.py │ dingtalk.py(+dingtalk_stream) │ wecom.py │ mock_feed.py                   │
└──────────────────────────────────────┬─────────────────────────────────────────────────┘
                                        │ 平台开放接口 / Webhook
                              飞书 ｜ 钉钉 ｜ 企业微信
```

**架构交互要点**：
- 适配器隔离平台差异，核心服务只面对统一消息体；新增平台只补适配器。
- 双轨模式：`mock` 用内置模拟源演示，无需凭证；`real` 走真实凭证与开放接口。
- 配置外部化：凭证、开关、阈值全部来自环境变量 / `.env`，不入库、不进 Git。
- 进程模型：gunicorn `gthread -w 1 --threads 8`——SSE 长连接占线程，单 worker 保证 SQLite 写串行。

## 4. 核心接口

OpenAPI 3.x 契约见 `contracts/openapi.json`，统一消息体见 `contracts/message.schema.json`。

| 方法 | 路径 | 用途 |
|---|---|---|
| POST | `/api/login` `/api/logout` | 会话登录 / 退出 |
| GET | `/api/overview` | 平台、状态、待办统计概览 |
| GET | `/api/messages` | 消息列表（平台/状态筛选、limit 截断） |
| GET | `/api/messages/{id}` | 消息详情与 trace 时间线 |
| POST | `/api/messages/{id}/display` | 标记已展示 |
| POST | `/api/messages/{id}/process` | 标记已处理，进入待回复 |
| POST | `/api/messages/{id}/reply` | 提交回复，出站并回流状态 |
| POST | `/api/messages/{id}/confirm` | 回执确认 |
| GET | `/api/conversations` | 聚合会话列表（未读数、最近消息） |
| GET | `/api/conversations/thread` | 会话消息串 |
| POST | `/api/conversations/reply` | 按上下文回复发信人 |
| POST | `/api/conversations/direct` | 主动发起私聊 |
| GET/POST | `/api/todos` `/api/todos/{id}/done` | 跨平台待办与完成标记 |
| GET | `/api/stream` | SSE 推送 message / todo / pipeline 事件 |
| POST | `/webhook/{platform}` | 三平台统一入站回调 |
| GET | `/healthz` | 健康检查（模式、缺失凭证告警） |

统一消息体关键字段：`platform`、`conversation_id`、`conversation_type`、`sender`、`text`、`message_type`、`external_msg_id`、`received_at`、`raw_payload`。

## 5. 表结构（SQLite DDL，见 `contracts/schema.sql`）

| 表 | 职责 | 主要字段 / 索引 |
|---|---|---|
| `messages` | 入库消息主表 | `id`、`platform`、`conversation_id`、`conversation_type`、`sender`、`text`、`message_type`、`state`、`external_msg_id`、`created_at`；索引创建时间、平台、会话；`(platform, external_msg_id)` 唯一约束 |
| `replies` | 回复记录（会话续写依据） | `id`、`message_id`、`platform`、`conversation_id`、`content`、`platform_msg_id`、`created_at` |
| `traces` | 状态 / 出站轨迹审计 | `message_id`、`event`、`detail`、`created_at` |
| `todos` | 跨平台待办 | `id`、`platform`、`title`、`sender`、`due_at`、`state`、`created_at`；索引 `(state, due_at)` |

> `conversations` 不建独立表：由 `messages` + `replies` 按 `(platform, conversation_id)` 聚合最近消息、未读数与对方信息，避免双写不一致。

## 6. 三平台能力边界（实测口径）

| 能力 | 飞书 | 钉钉 | 企业微信 |
|---|---|---|---|
| 机器人单聊收发 | ✅ 已实测 | ✅ 已实测 | ✅ 应用单聊 |
| 群聊入站 | ✅ 内部 / 外部群 | ✅ Stream 内部群；Outgoing 接入中 | ⚠️ 回调不收群聊，群方向仅 Webhook 出站 |
| 群聊出站 | ✅ 群内回复 | ✅ 群机器人 Webhook | ⚠️ 群机器人 Webhook 通知 |
| 外部协作 | ✅ 对外共享已开，外部群双向闭环实测 | 内部为主 | 外部客户群双向无官方 API |

## 7. 可靠性与非功能

- **幂等**：入站按平台 + 外部消息 ID 去重；重复回调只留 trace。
- **退避重试**：出站失败指数退避（0.5s 起、最多 5 次），打满转死信 `dead`，不无限重试。
- **凭证刷新**：token 失效（401/403/40014）立即刷新并重发一次；业务错误不多打。
- **超时**：平台 HTTP 10s；SQLite 连接 15s。
- **可观测**：`traces` 记录每步状态与异常；`/healthz` 暴露模式与缺失凭证；前端时间线可追溯。
- **测试基线**：本地 166 单测全绿；异常边界见 `docs/testing/edge-cases.md`，闭环走查见 `docs/testing/e2e-walkthrough.md`。

## 8. 部署指南

### 8.1 本机 / 演示（mock 开箱即用）

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python app.py        # 打开 http://127.0.0.1:8000，demo / demo1234
```

### 8.2 干净 Linux（venv + gunicorn，已实测）

```bash
git clone <repo> umm && cd umm
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-prod.txt
cp .env.example .env            # 改 UMM_USER / UMM_PASSWORD / UMM_SECRET_KEY
gunicorn -k gthread -w 1 --threads 8 --graceful-timeout 10 \
  -b 127.0.0.1:8000 "app:create_app()"
curl -s http://127.0.0.1:8000/healthz
```

### 8.3 容器化

```bash
cp .env.example .env
docker compose up -d --build
docker compose logs -f
```

镜像基于 `python:3.12-slim`，内置 HEALTHCHECK；`data/` 卷持久化。SSE 反向代理必须 `proxy_buffering off` 并放宽读超时。完整步骤、systemd / Nginx 配置、排错与回滚见 `docs/deployment.md`、`docs/部署到公网服务器.md`。

### 8.4 故障排查与回滚

排查顺序：`/healthz` → 服务日志 → `traces` 表 → 排错表。代码回滚到上一提交后重启；数据用 `.backup` 快照恢复；`.env` 改动先备份。平台侧已发消息与外部群关系需在开放平台后台手动处理，后端不可撤销。

## 9. AI 集成说明（可选增强，主闭环无依赖）

- **定位**：AI 能力作为决赛前可选增强项，主闭环（接收—回复—回流）在无 AI 时完整可用，不阻塞 G4 验收。
- **预留降级点**：消息摘要、分类建议、回复草稿等 AI 调用挂在服务层旁路；调用失败时主流程降级为不附加 AI 结论，不影响入库、展示与人工回复。
- **可降级约束**：AI 调用需带超时与失败兜底；结果仅作建议，最终回复由人工在工作台确认后发出。
- **当前状态**：本期以规则化状态机与会话聚合为主；AI 摘要/建议接口位已在架构上预留，待接入具体模型后补对应故障注入测试。

## 10. 演示路径与遗留

- **演示主线**：登录 → 概览与消息流 → 打开详情 → 标记处理 → 回复 → 观察状态回流与 trace；再走会话续写与待办完成。
- **遗留与人工前置**：钉钉 Outgoing 后台回调配置与群内回测；外部成员首聊审核；演示视频、纯净环境两次演练、模拟答辩由本人录制 / 复核。最新交接见 `.harness/progress.md`。

# 系统架构

对应任务：DS-01（架构设计与技术选型）。技术选型的理由见 [ADR 0001](./adr/0001-technology-stack.md)。

## 一句话定位

把飞书、钉钉、企业微信三个平台的事件收进一套内部格式，统一存储、统一展示、统一回复，并在同一个工作台上把跨平台待办汇总起来。这是参赛作品的可运行实现，不是纸面设计。

## 分层

```
平台侧                 接入层                核心层                 展示层
─────────            ─────────            ─────────             ─────────
飞书事件  ──webhook──▶ adapters/feishu.py ─┐
飞书回调  ──stream───▶ adapters/feishu*    ├─▶ core/schema.py      ┐
钉钉消息  ──stream───▶ adapters/dingtalk.py┤   格式校验与统一       │
钉钉回调  ──webhook──▶                     ┘                       ├─▶ SQLite
                                                                  │   messages
演示数据  ──mock─────▶ adapters/mock_feed.py ─▶ core/service.py ───┤   traces
                                                编排状态与流转     │   todos
                                                                  │
                                             core/state_machine.py ┘
                                                       │
                                                       ▼ bus（进程内发布订阅）
                                                 SSE /api/stream ──▶ web/ 静态页面
```

| 层 | 位置 | 职责 | 依赖方向 |
|---|---|---|---|
| 接入层（Adapter） | `adapters/` | 验签、解析平台结构、转成内部消息、发消息回平台 | 只依赖 `core/schema`、`config` |
| 核心层（核心服务） | `core/` | 格式校验、状态机、幂等入库、待办聚合、事件广播 | 不 import 任何 adapter 的具体实现 |
| 展示层 | `web/` | 单页工作台：消息列表、详情流水线、回复、待办抽屉 | 只走 HTTP 与 SSE，不碰数据库 |

依赖只能从上往下：`app.py` → `core` → `adapters` 的接口，反向不允许。新增平台时只写一个 adapter 并在 `service` 里注册，核心层代码不动。

## 关键设计

**统一消息体先行。** 平台原始结构差异（飞书的 `event.message.content` 是字符串里的 JSON，钉钉是嵌套的 `text.content`）全部在 adapter 里吃掉，出 adapter 之后只有 `contracts/message.schema.json` 一种形状。

**幂等按平台隔离。** 唯一键是 `(platform, event_id)`。早期版本只对 `event_id` 做唯一，两个平台各自编号，撞号就会把真实消息误判成重复丢弃，已通过 ADR 0002 修正并带自动迁移。

**状态机是唯一合法入口。** 所有状态变化都过 `core/state_machine.py`，非法流转抛 `IllegalTransition`，接口层统一转 409。发送失败不是直接标死信，而是 `replying → send_failed → dead`，避免消息永远卡在「回复中」。

**待办是消息的派生视图，不是第二套数据。** `msg_type=todo` 的消息入库后同步写 `todos` 表，`todos.id` 等于消息 id；勾选完成写一条 `todo_done` 流水，消息本体保留，便于追溯。

**推送用 SSE 而不是 WebSocket。** 只有服务端到浏览器的单向事件，SSE 浏览器原生支持、断线自动重连、过代理只走一条 HTTP，省掉心跳和握手代码。取舍见 ADR 0003。

## 运行形态

- 单进程 Flask + 内置线程：SSE 长连接占线程，生产环境建议用 `gunicorn --worker-class gthread` 并在前面放 Nginx（`X-Accel-Buffering: no` 已设）。
- 存储为 SQLite（WAL 模式），三张表；并发写靠进程内锁串行化，量级在单机演示范围内足够。
- 钉钉走 Stream 长连接（可选），飞书走 webhook 回调；两者与 `UMM_MODE` 无关，模拟模式下也能同时接真实消息。

## 未纳入本期

- 企业微信：`config` 与前端已留位，adapter 未实现。
- 多租户与权限分级：当前只有一个登录账号（`UMM_USER`），没有角色概念。
- 消息全文检索：SQLite FTS5 未启用，列表按时间筛选。
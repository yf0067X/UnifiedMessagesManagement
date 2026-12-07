# ADR 0003：实时推送选 SSE 而非 WebSocket

- 状态：已采纳
- 日期：2026-12-07
- 关联：DS-05（接口契约）、FR-05（实时刷新）

## 背景

工作台需要「新消息一到列表就出现」，且要让评审直观看到消息在管道里流动。候选方案：

1. 前端定时轮询 `/api/messages`；
2. WebSocket 双向长连接；
3. SSE（Server-Sent Events）。

## 决策

用 SSE，接口为 `GET /api/stream`，`text/event-stream`。

## 理由

**方向是单向的。** 所有写操作都走普通 POST（回复、确认、勾选待办），浏览器不需要通过长连接发数据。WebSocket 的双向能力在这里完全闲置，却要额外承担握手、心跳保活、断线重连、代理升级（`Upgrade` 头）这些问题。

**浏览器原生支持。** `new EventSource('/api/stream')` 自带自动重连，服务端下发 `retry: 3000` 就能控制重连间隔。WebSocket 的重连逻辑要自己写。

**实现只有二十行。** Flask 里一个生成器 + `bus` 订阅队列即可；15 秒无事件发注释行 `: keep-alive` 防代理断流。WebSocket 需要引入 `flask-sock` 或 `flask-socketio`，多一个依赖和一层抽象。

**调试成本低。** `curl -N http://127.0.0.1:8000/api/stream` 就能看到全部事件，答辩时可以现场打开两个终端演示。

## 后果

- SSE 在 HTTP/1.1 下浏览器同域最多 6 个连接，本页面只开一个，无影响。
- 若部署在 Nginx 后，必须关掉响应缓冲（`proxy_buffering off`；应用已返回 `X-Accel-Buffering: no`），否则事件会被攒住，看起来像「推送不动」。
- 服务端每个连接占一个线程。`gunicorn` 必须用 `gthread` worker 并给足线程数；`gevent`/`eventlet` 也可以，但当前依赖里没有。
- 没有事件回放能力：断线期间的事件会丢，前端重连后一律重新拉全量列表。数据量在演示范围内（≤200 条）无压力。

## 备选方案

- **轮询**：实现最简单，但延迟 2~5 秒，且每次都查库，演示效果差。
- **WebSocket**：双向能力闲置，多依赖多代码，不划算。
- 若以后需要「客户端订阅特定会话」或双向信令，再换 WebSocket，`bus` 这层抽象可以保留不动。
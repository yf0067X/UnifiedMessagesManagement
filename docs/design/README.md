# 设计交付物索引

对应 G2 门禁与 DS-01~DS-05。所有文档都按**当前代码**写成，不做未实现的承诺；与代码冲突时以代码为准，并应回头修文档。

## DS 任务对照

| 任务 | 交付物 | 状态 |
|---|---|---|
| DS-01 架构设计与技术选型 | [architecture.md](./architecture.md)、[adr/0001-technology-stack.md](./adr/0001-technology-stack.md) | 完成 |
| DS-02 统一消息体 | [../../contracts/message.schema.json](../../contracts/message.schema.json)（JSON Schema + 双平台字段映射） | 完成 |
| DS-03 消息状态机 | [state-machine.md](./state-machine.md)（与 `config.STATUS_FLOW` 对齐） | 完成 |
| DS-04 数据模型 | [data-model.md](./data-model.md)、[../../contracts/schema.sql](../../contracts/schema.sql) | 完成 |
| DS-05 接口契约 | [../../contracts/openapi.json](../../contracts/openapi.json)（REST + SSE 事件扩展）、[ui-prototype.md](./ui-prototype.md) | 完成 |

## 补充 ADR

- [0002 幂等键改为 (platform, event_id)](./adr/0002-idempotency-key-per-platform.md)：修掉跨平台撞号丢消息的隐患，含自动迁移方案。
- [0003 实时推送选 SSE](./adr/0003-sse-over-websocket.md)：为什么不引 WebSocket。
- [0004 钉钉入站走 Stream 长连接](./adr/0004-dingtalk-inbound-stream.md)：为什么不开 HTTP Outgoing 回调，以及日后切换的前置条件。

## 自检命令

```bash
python .harness/scripts/harness.py json contracts/message.schema.json
python .harness/scripts/harness.py openapi contracts/openapi.json
python -m unittest discover -s tests          # 73 个用例
node --check web/static/app.js
```

`contracts/schema.sql` 可直接在空库上执行验证：

```bash
sqlite3 /tmp/check.db < contracts/schema.sql
```

## 契约冻结后的变更流程

G2 冻结后，改契约必须先写 ADR，评估核心层 / 适配器 / 前端 / 测试的影响面，取得批准后再同步更新相关任务与验证。禁止为了迁就某个实现而静默放宽契约（例如允许缺字段入库、允许非法状态跳转）。

## 已知与契约的差距

- `openapi.json` 里 `Message` 用外部 `$ref` 指向 `message.schema.json`，部分老工具不解析外部引用；阅读时以 `message.schema.json` 为准。
- OpenAPI 未描述首屏 boot JSON，它在 `/` 返回的 HTML 里，属于实现细节而非对外契约。
- 企业微信只出现在枚举里，没有 adapter，调用会返回 400 `BAD_PLATFORM`。
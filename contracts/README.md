# 可执行契约

本目录的四个文件是 G2 的交付物，都是**能直接校验**的，不是说明文档：

| 文件 | 内容 | 校验方式 |
|---|---|---|
| `message.schema.json` | 统一消息 JSON Schema（含 `text`/`file`/`todo` 三种内容结构与双平台字段映射） | `python .harness/scripts/harness.py json contracts/message.schema.json` |
| `openapi.json` | OpenAPI 3.1，全部 REST 接口 + SSE 事件契约（`x-sse-events`） | `python .harness/scripts/harness.py openapi contracts/openapi.json` |
| `schema.sql` | SQLite DDL、唯一约束、索引与常用查询 | `sqlite3 /tmp/check.db < contracts/schema.sql` |
| `README.md` | 本文件 | — |

设计说明（架构、状态机、数据模型、界面）在 [`docs/design/`](../docs/design/README.md)。

## 约定

- **契约是上游。** 代码与契约不一致时改代码，不改契约；确需改契约先写 ADR。
- **唯一键是 `(platform, event_id)`。** 不是 `event_id` 单列，原因见 ADR 0002。
- **状态流转只能走 `config.STATUS_FLOW`。** OpenAPI 里每个状态推进接口都标了 409 `ILLEGAL_TRANSITION`。
- **错误码固定四种**：404 `NOT_FOUND`、409 `ILLEGAL_TRANSITION`、400 `BAD_PLATFORM`/`INTERNAL`。文案对外脱敏，堆栈只进日志。

## 校验命令

```bash
python .harness/scripts/harness.py json contracts/message.schema.json
python .harness/scripts/harness.py openapi contracts/openapi.json
python .harness/scripts/harness.py gate G2
```

G2 冻结后，任何契约变更必须先写 ADR、评估核心/连接器/前端/QA 影响并取得审批，再更新相关任务验证。禁止为了适配某个实现而静默降低契约要求。
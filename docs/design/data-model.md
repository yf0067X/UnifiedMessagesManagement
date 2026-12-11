# 数据模型

对应任务：DS-04。DDL 见 [`contracts/schema.sql`](../../contracts/schema.sql)，实现见 `core/store.py`。

## 实体关系

```
            ┌───────────────────────────────┐
            │           messages            │
            ├───────────────────────────────┤
            │ PK id                         │
            │ UQ (platform, event_id)       │  ◀── 幂等键
            │ conversation_id/name          │
            │ sender_id/name                │
            │ msg_type  text|file|todo      │
            │ content   JSON                │
            │ status / version              │
            └───────┬───────────────┬───────┘
                    │1              │1
                    │               │0..1（只有 todo 类型才有）
                    │N              │1
            ┌───────▼───────┐   ┌───▼────────────┐
            │    traces     │   │     todos      │
            ├───────────────┤   ├────────────────┤
            │ PK id (自增)  │   │ PK id = 消息 id│
            │ message_id    │   │ message_id     │
            │ status/at/note│   │ UQ(platform,   │
            └───────────────┘   │    event_id)   │
                                │ title/detail   │
                                │ owner/due_at   │
                                │ state open|done│
                                └────────────────┘
```

三张表（外加出站 `replies`），没有外键约束（SQLite 默认不开启 `foreign_keys`，靠应用层保证）。`todos.message_id` 指向 `messages.id`，`todos.id` 与之一致，便于两条线互相追溯。

**会话 conversations 是派生视图，不落独立表。** 会话列表由 `messages` 与 `replies` 按 `(platform, conversation_id)` 聚合得出（见 `store.list_conversations` / `list_outbound_conversations`），不单独建 `conversations` 表；会话名、成员等冗余字段随最新一条消息回写，演示量级下避免再维护一份易不一致的会话主数据。

## 表设计要点

**messages**

- 主键用 `uuid4().hex` 的 32 位字符串而不是自增整数：消息可能在多进程/多实例下生成，自增会冲突。
- `content` 存 JSON 文本，不用拆列——`text`/`file`/`todo` 三种结构差异大，拆列会造出一堆空字段。查询不依赖内容内部字段，代价可接受。
- 会话与发送人拆成 `_id`/`_name` 两组列：飞书的名称要额外调接口换，取不到时留空，不能因为名字缺失丢消息。
- `version` 是乐观锁，`UPDATE ... WHERE id = ? AND version = ?` 保证并发只有一个写成功。

**traces**

- 只增不改，一条消息的完整生命周期按 `at` 排序即是时间线。
- `status` 列存两种东西：动作后的状态（`stored`、`replied`）和动作名（`todo_done`）。为了不改表结构复用同一列，代价是语义要靠 `note` 区分。

**todos**

- 不是独立业务对象，是 `msg_type=todo` 消息的派生视图。消息被清库时一起清（`reset_demo_data` 里显式 `DELETE FROM todos`），避免孤儿。
- `state` 只有 `open`/`done`，不做「进行中/已取消」——需求里没有，加了就得同步改状态机和前端。
- 逾期不落库，查询时用 `due_at < 今天 AND state = 'open'` 算，省一个每天要跑的定时任务。

## 索引与查询

| 索引 | 覆盖的查询 |
|---|---|
| `idx_messages_created(created_at DESC)` | 列表默认按时间倒序，最常用 |
| `idx_messages_platform(platform)` | 按平台筛选 |
| `idx_traces_message(message_id)` | 详情页读时间线 |
| `idx_todos_state(state, due_at)` | 待办列表「未完成优先 + 截止升序」 |

「状态」维度没建索引：状态值的区分度低（11 种但集中在 2~3 种），演示数据量下全表扫描比走索引再回表更快。数据量上万后再补 `(status, created_at)`。

## 迁移历史

| 版本 | 变更 | 迁移方式 |
|---|---|---|
| v1 | 三表初版，`event_id` 单列唯一 | — |
| v2 | 幂等键改为 `(platform, event_id)` | `init_db` 检测老结构后重建表 + 搬数据，见 ADR 0002 |

迁移是自动的，启动即执行；老库建议先备份 `data/umm.db`。`tests/test_dedup_key.py` 覆盖了「老库升级后数据不丢」与「重复执行 `init_db` 不破坏数据」。

## 容量与清理

- 单条消息平均 1~2 KB，十万条约 200 MB，SQLite 完全无压力。
- 当前没有自动清理。长期运行需要按 `created_at` 归档：把 90 天前的 `confirmed`/`dead` 消息导出后删除，`traces` 级联清理。
- WAL 模式下 `-wal` 文件可能增长到几十 MB，`PRAGMA wal_checkpoint(TRUNCATE)` 可回收；正常关闭连接时会自动 checkpoint。
# ADR 0002：幂等键改为 (platform, event_id)

- 状态：已采纳，已实现自动迁移
- 日期：2026-12-07
- 关联：DS-04（数据模型）、NFR-03（不丢消息）

## 背景

第一版建表时把 `event_id` 设成单列 `UNIQUE`，理由是「同一事件重复投递只入一条」。这个假设在两个平台并存时不成立：

- 飞书 `header.event_id` 是平台生成的 UUID；
- 钉钉的 `msgId` 是长数字串。

两边各自编号，值域完全独立，撞号是概率问题而不是逻辑不可能。一旦撞上，后到的真实消息会被 `INSERT` 的 `IntegrityError` 当成重复吞掉，返回 `duplicate`，平台侧看到「成功」，系统里却没有这条消息——这是最难排查的丢消息方式。

审查报告把它归为数据模型的隐性问题：单平台测试永远不会暴露，接入第二个平台后才会出现。

## 决策

唯一约束改为 `UNIQUE (platform, event_id)`：

```sql
CREATE TABLE messages (
    ...
    UNIQUE (platform, event_id)
);
```

`todos` 表同理。`insert_message` 仍然靠捕获 `IntegrityError` 返回 `False`，接口层行为不变（重复仍回 `duplicate`），只是判定范围收窄到「同一平台的同一事件」。

## 迁移

SQLite 不能 `ALTER` 约束，`init_db` 里做一次性重建：

1. `ALTER TABLE messages RENAME TO messages_v1`；
2. 按新结构建 `messages`；
3. `INSERT INTO messages SELECT ... FROM messages_v1`；
4. `DROP TABLE messages_v1`；
5. 重建四个索引（改表名会带走索引）。

检测方式：读 `sqlite_master.sql`，去掉空白后若含 `EVENT_IDTEXTNOTNULLUNIQUE` 且不含 `UNIQUE(PLATFORM,EVENT_ID)`，判定为老结构。新库建表即为新结构，不会重复迁移。

## 后果

- 老库启动时自动升级，数据与流水记录原样保留（`tests/test_dedup_key.py` 有专门用例覆盖）。
- 迁移不是事务级原子操作。执行前建议备份 `data/umm.db`；迁移失败会抛错中断，不会静默吞异常。老库体量小（几 MB），实际耗时在毫秒级。
- `event_id` 单独查询不再唯一，代码里凡是用 `event_id` 定位消息的地方都必须带 `platform`。当前代码没有这种查询，后续新增需注意。

## 备选方案

- **在 event_id 里拼平台前缀**（如 `feishu:xxx`）：能绕过约束问题，但把平台信息编码进业务 ID，破坏「event_id 与平台无关」的语义，跨平台排查时容易误解。
- **只做应用层查重**（先 SELECT 再 INSERT）：并发下会双写，且丢失数据库层兜底，不如唯一约束可靠。
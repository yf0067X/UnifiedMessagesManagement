-- 统一消息管理 SQLite DDL
-- 与 core/store.py 的 init_db 保持一致；换 MySQL 时把 AUTOINCREMENT、TEXT 主键等按方言调整即可。
-- 幂等键说明：messages / todos 的唯一约束是 (platform, event_id)，不是 event_id 单列。
-- 两个平台各自编号，单列唯一会撞号丢消息。

PRAGMA journal_mode = WAL;

-- ---------------------------------------------------------------- 消息
CREATE TABLE IF NOT EXISTS messages (
    id                TEXT PRIMARY KEY,              -- uuid4().hex
    platform          TEXT NOT NULL,                 -- feishu / dingtalk / wecom
    event_id          TEXT NOT NULL,                 -- 平台事件 ID，幂等键的一部分
    conversation_id   TEXT NOT NULL,                 -- 飞书 chat_id / 钉钉 conversationId
    conversation_name TEXT,
    sender_id         TEXT NOT NULL,                 -- 飞书 open_id / 钉钉 senderId
    sender_name       TEXT NOT NULL,
    msg_type          TEXT NOT NULL,                 -- text / file / todo
    content           TEXT NOT NULL,                 -- JSON，结构随 msg_type 变化
    reply_to          TEXT,                          -- 回复目标，普通消息为 NULL
    reply_context     TEXT,                          -- JSON，回复时原路返回的凭证（钉钉 sessionWebhook / 企微 userid）
    chat_type         TEXT,                          -- direct 单聊 / group 群聊；空表示老数据，退回启发式判定
    status            TEXT NOT NULL,                 -- 见 docs/design/state-machine.md
    version           INTEGER NOT NULL DEFAULT 1,    -- 乐观锁版本号，每次流转 +1
    created_at        TEXT NOT NULL,                 -- YYYY-MM-DD HH:MM:SS（本地时间）
    updated_at        TEXT NOT NULL,
    CONSTRAINT uq_messages_platform_event UNIQUE (platform, event_id)
);

CREATE INDEX IF NOT EXISTS idx_messages_created  ON messages(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_platform ON messages(platform);
-- 聊天窗口按会话拉消息，这个联合索引正好覆盖
CREATE INDEX IF NOT EXISTS idx_messages_conv     ON messages(platform, conversation_id, created_at);

-- ---------------------------------------------------------------- 我方发出的消息
-- 和 messages 分开存：入站消息有状态机、要原路回复；出站只是一句「我说过的话」，
-- 不该参与未读、待处理这些统计。分开之后会话线程才能把两边按时间排在一起。
CREATE TABLE IF NOT EXISTS replies (
    id                TEXT PRIMARY KEY,
    message_id        TEXT,                          -- 回的是哪条入站消息，主动发起时为空
    platform          TEXT NOT NULL,
    conversation_id   TEXT NOT NULL,
    conversation_name TEXT,
    text              TEXT NOT NULL,
    channel           TEXT,                          -- app / single / session / webhook / mock
    platform_msg_id   TEXT,
    created_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_replies_conv ON replies(platform, conversation_id, created_at);

-- ---------------------------------------------------------------- 流转记录
-- 一条消息每次状态变化或关键动作都追加一行，只增不改，用于详情页时间线排障。
CREATE TABLE IF NOT EXISTS traces (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id  TEXT NOT NULL,
    status      TEXT NOT NULL,   -- 动作后的状态，或 receive/verify/parse/send/todo_done 等动作名
    at          TEXT NOT NULL,
    note        TEXT
);

CREATE INDEX IF NOT EXISTS idx_traces_message ON traces(message_id);

-- ---------------------------------------------------------------- 待办
-- msg_type=todo 的消息入库后自动生成一条；id 与来源消息 id 相同。
CREATE TABLE IF NOT EXISTS todos (
    id          TEXT PRIMARY KEY,
    message_id  TEXT,
    platform    TEXT NOT NULL,
    event_id    TEXT NOT NULL,
    title       TEXT NOT NULL,
    detail      TEXT,
    owner       TEXT,
    due_at      TEXT,                                -- YYYY-MM-DD，NULL 表示不设截止
    state       TEXT NOT NULL DEFAULT 'open',        -- open / done
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    CONSTRAINT uq_todos_platform_event UNIQUE (platform, event_id)
);

-- 列表默认「未完成优先 + 截止日期升序」，这个索引正好覆盖
CREATE INDEX IF NOT EXISTS idx_todos_state ON todos(state, due_at);

-- ---------------------------------------------------------------- 常用查询
-- 最近 60 条：
--   SELECT * FROM messages ORDER BY created_at DESC LIMIT 60;
-- 某平台未回复：
--   SELECT * FROM messages WHERE platform = 'feishu' AND status IN ('received','stored','displayed','processed');
-- 未完成待办（逾期在前）：
--   SELECT * FROM todos WHERE state = 'open' ORDER BY (due_at IS NULL), due_at ASC;
-- 各平台待办数：
--   SELECT platform, COUNT(*) FROM todos WHERE state = 'open' GROUP BY platform;
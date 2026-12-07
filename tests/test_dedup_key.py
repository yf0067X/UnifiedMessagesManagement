"""幂等键与老库迁移的测试。

背景：早期版本把 event_id 单个字段设成 UNIQUE，两个平台各自编号，
一旦撞号，后到的真实消息会被当成重复直接丢掉。现在改成
UNIQUE(platform, event_id)，这里验证两件事：

1. 同一平台同一事件仍然只入库一条（幂等没被破坏）；
2. 不同平台用同一个 event_id 能各存一条（新约束生效）；
3. 老结构的库启动时能自动迁移，数据不丢。
"""

import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
from core import schema, store  # noqa: E402

LEGACY_DDL = """
CREATE TABLE messages (
    id              TEXT PRIMARY KEY,
    platform        TEXT NOT NULL,
    event_id        TEXT NOT NULL UNIQUE,
    conversation_id TEXT NOT NULL,
    conversation_name TEXT,
    sender_id       TEXT NOT NULL,
    sender_name     TEXT NOT NULL,
    msg_type        TEXT NOT NULL,
    content         TEXT NOT NULL,
    reply_to        TEXT,
    status          TEXT NOT NULL,
    version         INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE TABLE traces (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id  TEXT NOT NULL,
    status      TEXT NOT NULL,
    at          TEXT NOT NULL,
    note        TEXT
);
CREATE TABLE todos (
    id          TEXT PRIMARY KEY,
    message_id  TEXT,
    platform    TEXT NOT NULL,
    event_id    TEXT NOT NULL UNIQUE,
    title       TEXT NOT NULL,
    detail      TEXT,
    owner       TEXT,
    due_at      TEXT,
    state       TEXT NOT NULL DEFAULT 'open',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""


def _make(platform: str, event_id: str) -> dict:
    return schema.make_message(
        platform=platform,
        event_id=event_id,
        conversation={"id": "c1", "name": "测试群"},
        sender={"id": "u1", "name": "张三"},
        msg_type="text",
        content={"text": "hello"},
    )


class DedupKeyTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_db = config.DB_PATH
        config.DB_PATH = os.path.join(self._tmp.name, "dedup.db")
        store.init_db()

    def tearDown(self):
        config.DB_PATH = self._orig_db
        self._tmp.cleanup()

    def test_same_platform_same_event_is_deduped(self):
        self.assertTrue(store.insert_message(_make("feishu", "evt-1")))
        self.assertFalse(store.insert_message(_make("feishu", "evt-1")))
        self.assertEqual(1, store.stats()["total"])

    def test_different_platform_can_share_event_id(self):
        # 飞书和钉钉各自编号，撞号是可能的；撞号不能丢消息
        self.assertTrue(store.insert_message(_make("feishu", "evt-1")))
        self.assertTrue(store.insert_message(_make("dingtalk", "evt-1")))
        self.assertEqual(2, store.stats()["total"])


class LegacyMigrationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_db = config.DB_PATH
        config.DB_PATH = os.path.join(self._tmp.name, "legacy.db")

    def tearDown(self):
        config.DB_PATH = self._orig_db
        self._tmp.cleanup()

    def test_init_db_migrates_old_unique_constraint(self):
        conn = sqlite3.connect(config.DB_PATH)
        conn.executescript(LEGACY_DDL)
        conn.execute(
            """
            INSERT INTO messages (
                id, platform, event_id, conversation_id, conversation_name,
                sender_id, sender_name, msg_type, content, reply_to,
                status, version, created_at, updated_at
            ) VALUES ('m1', 'feishu', 'evt-1', 'c1', '群', 'u1', '张三',
                      'text', '{"text": "老数据"}', NULL, 'stored', 1,
                      '2026-12-01 10:00:00', '2026-12-01 10:00:00')
            """
        )
        conn.execute(
            """
            INSERT INTO traces (message_id, status, at, note)
            VALUES ('m1', 'stored', '2026-12-01 10:00:00', '老记录')
            """
        )
        conn.commit()
        conn.close()

        store.init_db()

        # 老数据还在
        migrated = store.get_message("m1")
        self.assertIsNotNone(migrated)
        self.assertEqual("老数据", migrated["content"]["text"])
        self.assertEqual(1, len(store.get_traces("m1")))

        # 迁移后两个平台可以共用同一个 event_id
        self.assertTrue(store.insert_message(_make("dingtalk", "evt-1")))
        self.assertEqual(2, store.stats()["total"])

        # 同一平台重复仍然被拦
        self.assertFalse(store.insert_message(_make("feishu", "evt-1")))

    def test_init_db_is_idempotent(self):
        store.init_db()
        store.init_db()  # 第二次跑不应报错，也不该重建表丢数据
        self.assertTrue(store.insert_message(_make("feishu", "evt-9")))
        store.init_db()
        self.assertEqual(1, store.stats()["total"])


if __name__ == "__main__":
    unittest.main()
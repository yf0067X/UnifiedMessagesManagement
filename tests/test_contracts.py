"""契约与实现的一致性测试。

契约文档最容易腐烂的地方是「写完就不管了」，所以这里用测试把三份契约
钉死在代码上：

1. message.schema.json 的必填字段必须和 make_message 真实产出的字段完全一致；
2. openapi.json 里必须覆盖 Flask 全部对外路由，反过来也不能有幽灵路由；
3. schema.sql 必须能在空库执行，且唯一约束确实是 (platform, event_id)。

跑法：python -m unittest tests.test_contracts
"""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import app as app_module  # noqa: E402
from core import schema  # noqa: E402

CONTRACTS = os.path.join(ROOT, "contracts")


def _load(name: str) -> dict:
    with open(os.path.join(CONTRACTS, name), encoding="utf-8") as f:
        return json.load(f)


class MessageSchemaTest(unittest.TestCase):
    def setUp(self):
        self.spec = _load("message.schema.json")

    def test_required_fields_match_runtime_message(self):
        message = schema.make_message(
            platform="feishu",
            event_id="evt-1",
            conversation={"id": "c1", "name": "群"},
            sender={"id": "u1", "name": "张三"},
            msg_type="text",
            content={"text": "hi"},
        )
        self.assertEqual(set(self.spec["required"]), set(message.keys()))

    def test_content_definitions_cover_all_msg_types(self):
        msg_types = set(self.spec["properties"]["msg_type"]["enum"])
        defined = set(self.spec["$defs"].keys())
        self.assertEqual(
            {"text", "file", "todo"},
            msg_types,
            "msg_type 取值和 docs/design/state-machine.md 的要求不一致",
        )
        self.assertEqual({"textContent", "fileContent", "todoContent"}, defined)

    def test_status_enum_matches_config(self):
        import config

        self.assertEqual(set(config.STATUS_FLOW.keys()), set(self.spec["properties"]["status"]["enum"]))

    def test_platform_enum_matches_config(self):
        import config

        self.assertEqual(set(config.PLATFORM_LABEL.keys()), set(self.spec["properties"]["platform"]["enum"]))


class OpenAPITest(unittest.TestCase):
    def setUp(self):
        self.spec = _load("openapi.json")
        app = app_module.create_app()
        self.routes = set()
        for rule in app.url_map.iter_rules():
            if rule.endpoint == "static":
                continue
            path = str(rule.rule)
            # Flask 用 <x>，OpenAPI 用 {x}，统一成 OpenAPI 写法再比较
            while "<" in path and ">" in path:
                start = path.index("<")
                end = path.index(">")
                inner = path[start + 1:end].split(":")[-1]
                path = path[:start] + "{" + inner + "}" + path[end + 1:]
            self.routes.add(path)

    def test_every_route_is_documented(self):
        documented = set(self.spec["paths"].keys())
        missing = self.routes - documented
        self.assertFalse(missing, f"这些路由没有写进 openapi.json: {sorted(missing)}")

    def test_no_documented_route_is_missing(self):
        documented = set(self.spec["paths"].keys())
        extra = documented - self.routes
        self.assertFalse(extra, f"openapi.json 里有实现中不存在的路由: {sorted(extra)}")

    def test_every_operation_has_responses(self):
        for route, item in self.spec["paths"].items():
            for method, op in item.items():
                if method.lower() not in {"get", "post", "put", "patch", "delete"}:
                    continue
                self.assertTrue(op.get("responses"), f"{route} {method} 缺 responses")

    def test_sse_events_are_declared(self):
        events = {e["type"] for e in self.spec["x-sse-events"]["events"]}
        self.assertEqual({"message", "todo", "sent", "confirmed", "reply", "read"}, events)


class DDLTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self._tmp.name, "ddl.db")
        with open(os.path.join(CONTRACTS, "schema.sql"), encoding="utf-8") as f:
            ddl = f.read()
        conn = sqlite3.connect(self.db)
        conn.executescript(ddl)
        conn.commit()
        conn.close()

    def tearDown(self):
        self._tmp.cleanup()

    def _insert(self, conn, message_id, platform, event_id):
        conn.execute(
            """
            INSERT INTO messages (
                id, platform, event_id, conversation_id, sender_id, sender_name,
                msg_type, content, status, created_at, updated_at
            ) VALUES (?, ?, ?, 'c1', 'u1', '张三', 'text', '{"text":"x"}', 'stored',
                      '2026-12-07 10:00:00', '2026-12-07 10:00:00')
            """,
            (message_id, platform, event_id),
        )

    def test_tables_and_indexes_created(self):
        with closing(sqlite3.connect(self.db)) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        # sqlite_sequence 是 AUTOINCREMENT 自动建的，不算业务表
        self.assertTrue({"messages", "traces", "todos", "replies"}.issubset(tables), tables)
        self.assertIn("idx_todos_state", indexes)
        self.assertIn("idx_messages_created", indexes)
        self.assertIn("idx_messages_conv", indexes)

    def test_duplicate_allowed_across_platforms(self):
        with closing(sqlite3.connect(self.db)) as conn:
            self._insert(conn, "m1", "feishu", "evt-1")
            self._insert(conn, "m2", "dingtalk", "evt-1")  # 跨平台撞号必须允许
            with self.assertRaises(sqlite3.IntegrityError):
                self._insert(conn, "m3", "feishu", "evt-1")  # 同平台重复必须拦住
            conn.rollback()

    def test_default_state_is_open(self):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute(
                "INSERT INTO todos (id, platform, event_id, title, created_at, updated_at) "
                "VALUES ('t1', 'feishu', 'evt-1', '整理材料', '2026-12-07 10:00:00', '2026-12-07 10:00:00')"
            )
            state = conn.execute("SELECT state FROM todos WHERE id = 't1'").fetchone()[0]
            self.assertEqual("open", state)


if __name__ == "__main__":
    unittest.main()
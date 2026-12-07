"""跨平台待办聚合的测试。

覆盖：待办消息入库时自动生成待办、幂等、按平台/状态筛选、逾期标记、
勾选完成（含重复勾选）、清库，以及三个接口的正常与异常路径。
"""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module  # noqa: E402
import config  # noqa: E402
from adapters import mock_feed  # noqa: E402
from core import service, store  # noqa: E402


class TodoStoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_db = config.DB_PATH
        self._orig_limit = config.PARSE_FAILED_LIMIT
        # 这组用例造的是进程内事件，没有平台签名，得靠 mock 模式放行。
        # 显式钉住模式，别让本机 .env 里改成 real 之后整片用例跟着红。
        self._orig_mode = config.MODE
        config.MODE = "mock"
        config.DB_PATH = os.path.join(self._tmp.name, "todo.db")
        store.init_db()

    def tearDown(self):
        config.DB_PATH = self._orig_db
        config.PARSE_FAILED_LIMIT = self._orig_limit
        config.MODE = self._orig_mode
        self._tmp.cleanup()

    def test_todo_message_creates_todo_item(self):
        result = service.receive("feishu", mock_feed.make_todo_event("feishu", title="整理提交材料"), {}, preparsed=True)
        self.assertEqual("accepted", result["result"])

        todos = store.list_todos()
        self.assertEqual(1, len(todos))
        self.assertEqual("整理提交材料", todos[0]["title"])
        self.assertEqual("open", todos[0]["state"])
        self.assertEqual(result["message_id"], todos[0]["message_id"])

    def test_text_message_does_not_create_todo(self):
        service.receive("dingtalk", mock_feed.make_event("dingtalk"), {}, preparsed=True)
        self.assertEqual([], store.list_todos())

    def test_same_event_twice_keeps_single_todo(self):
        payload = mock_feed.make_todo_event("dingtalk", title="只该出现一次")
        service.receive("dingtalk", payload, {}, preparsed=True)
        service.receive("dingtalk", payload, {}, preparsed=True)
        self.assertEqual(1, len(store.list_todos()))

    def test_filter_by_platform_and_state(self):
        service.receive("feishu", mock_feed.make_todo_event("feishu"), {}, preparsed=True)
        service.receive("dingtalk", mock_feed.make_todo_event("dingtalk"), {}, preparsed=True)

        self.assertEqual(1, len(store.list_todos(platform="feishu")))
        self.assertEqual(2, len(store.list_todos(state="open")))
        self.assertEqual(0, len(store.list_todos(state="done")))

    def test_complete_todo_is_idempotent(self):
        todo_id = service.receive(
            "feishu", mock_feed.make_todo_event("feishu", title="勾一次就行"), {}, preparsed=True
        )["message_id"]

        first = store.complete_todo(todo_id)
        second = store.complete_todo(todo_id)

        self.assertEqual("done", first["state"])
        self.assertEqual("done", second["state"])
        self.assertEqual(1, store.todo_stats()["done"])

    def test_complete_unknown_todo_raises(self):
        with self.assertRaises(KeyError):
            store.complete_todo("no-such-todo")

    def test_overdue_flag_only_for_open_todos(self):
        # 造一条已经过期的待办：due_in_days=-1
        service.receive("feishu", mock_feed.make_todo_event("feishu", due_in_days=-1), {}, preparsed=True)
        todo = service.list_todos()[0]
        self.assertTrue(todo["overdue"])

        service.complete_todo(todo["id"])
        self.assertFalse(service.list_todos()[0]["overdue"])

    def test_stats_split_by_platform(self):
        service.receive("feishu", mock_feed.make_todo_event("feishu"), {}, preparsed=True)
        service.receive("feishu", mock_feed.make_todo_event("feishu"), {}, preparsed=True)
        service.receive("dingtalk", mock_feed.make_todo_event("dingtalk"), {}, preparsed=True)

        stats = store.todo_stats()
        self.assertEqual(3, stats["open"])
        self.assertEqual(2, stats["open_by_platform"]["feishu"])
        self.assertEqual(1, stats["open_by_platform"]["dingtalk"])

    def test_reset_clears_todos(self):
        service.receive("feishu", mock_feed.make_todo_event("feishu"), {}, preparsed=True)
        store.reset_demo_data()
        self.assertEqual([], store.list_todos())


class TodoApiTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig = {"DB_PATH": config.DB_PATH, "MODE": config.MODE,
                      "ALLOW_UNSIGNED_WEBHOOK": config.ALLOW_UNSIGNED_WEBHOOK}
        config.DB_PATH = os.path.join(self._tmp.name, "todo-api.db")
        config.MODE = "mock"
        config.ALLOW_UNSIGNED_WEBHOOK = False
        self.app = app_module.create_app()
        self.client = self.app.test_client()
        self.client.post("/api/login", json={
            "username": config.DEMO_USER,
            "password": config.DEMO_PASSWORD,
        })

    def tearDown(self):
        for key, value in self._orig.items():
            setattr(config, key, value)
        self._tmp.cleanup()

    def test_mock_todo_then_list_and_complete(self):
        created = self.client.post("/api/mock/todo", json={"platform": "dingtalk", "title": "接口联调"})
        self.assertEqual(200, created.status_code)
        self.assertEqual("accepted", created.get_json()["result"])

        listing = self.client.get("/api/todos?platform=dingtalk").get_json()
        self.assertEqual(1, listing["count"])
        self.assertEqual("接口联调", listing["items"][0]["title"])
        self.assertEqual("钉钉", listing["items"][0]["platform_label"])
        self.assertEqual(1, listing["stats"]["open"])

        todo_id = listing["items"][0]["id"]
        done = self.client.post(f"/api/todos/{todo_id}/done")
        self.assertEqual(200, done.status_code)
        self.assertEqual("done", done.get_json()["todo"]["state"])
        self.assertEqual(0, done.get_json()["stats"]["open"])

    def test_complete_unknown_todo_returns_404(self):
        resp = self.client.post("/api/todos/not-a-todo/done")
        self.assertEqual(404, resp.status_code)
        self.assertEqual("NOT_FOUND", resp.get_json()["code"])

    def test_mock_todo_unknown_platform_returns_400(self):
        resp = self.client.post("/api/mock/todo", json={"platform": "weibo"})
        self.assertEqual(400, resp.status_code)
        self.assertEqual("verify", resp.get_json()["stage"])

    def test_boot_payload_contains_todos(self):
        """首屏直接把待办塞进 HTML，打开就有内容，不用等接口。"""
        self.client.post("/api/mock/todo", json={"platform": "feishu"})
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("__BOOT__", html)
        self.assertIn("todos", html)


if __name__ == "__main__":
    unittest.main()
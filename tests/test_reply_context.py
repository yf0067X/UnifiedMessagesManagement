"""「回复原路返回」的单元测试。

为什么单独一个文件：这条链路横跨 解析 → 存储 → 发送 三层，
最容易出的错是「解析里取到了、存库时丢了、发送时没用上」，
所以每一层各测一段，最后再测一次降级顺序。

不碰真网络：所有外呼都用 mock 替换 _post_json，只断言请求地址和返回通道。
"""

import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
from adapters.dingtalk import DingTalkAdapter  # noqa: E402
from adapters.wecom import WeComAdapter  # noqa: E402
from core import schema, store  # noqa: E402

DINGTALK_PAYLOAD = {
    "msgId": "msg-reply-001",
    "senderNick": "姚锋",
    "senderId": "uid-001",
    "conversationId": "cid-group-1",
    "conversationTitle": "测试群",
    "conversationType": "2",
    "msgtype": "text",
    "text": {"content": "这句要在群里回我"},
    "sessionWebhook": "https://oapi.dingtalk.com/robot/sendBySession?session=abc",
    "sessionWebhookExpiredTime": int((time.time() + 3600) * 1000),
}


class ReplyContextParseTest(unittest.TestCase):
    def test_dingtalk_parse_keeps_session_webhook(self):
        """sessionWebhook 和过期时间都必须解析出来，否则回复只能落到私聊。"""
        msg = DingTalkAdapter().parse(DINGTALK_PAYLOAD)
        ctx = msg["reply_context"]
        self.assertEqual(
            "https://oapi.dingtalk.com/robot/sendBySession?session=abc",
            ctx["session_webhook"],
        )
        # 钉钉给的是毫秒，内部统一存秒
        self.assertAlmostEqual(
            DINGTALK_PAYLOAD["sessionWebhookExpiredTime"] / 1000,
            ctx["expires_at"],
            delta=2,
        )

    def test_dingtalk_parse_without_webhook_gives_empty_context(self):
        payload = dict(DINGTALK_PAYLOAD)
        payload.pop("sessionWebhook")
        msg = DingTalkAdapter().parse(payload)
        self.assertEqual({}, msg["reply_context"])

    def test_wecom_parse_keeps_sender_as_from_user(self):
        """企微应用回调的 FromUserName 就是回复时该发给谁。"""
        msg = WeComAdapter().parse({
            "msgid": "wm-1",
            "from_user": "YaoFeng",
            "msgtype": "text",
            "content": "收到请回复",
            "agent_id": "1000002",
        })
        self.assertEqual("YaoFeng", msg["reply_context"]["from_user"])


class ReplyContextStoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_db_path = config.DB_PATH
        config.DB_PATH = os.path.join(self._tmp.name, "reply.db")
        store.init_db()

    def tearDown(self):
        config.DB_PATH = self._orig_db_path
        self._tmp.cleanup()

    def test_round_trip(self):
        """存进去再读出来必须一模一样，JSON 序列化不能把结构吃掉。"""
        msg = schema.make_message(
            platform="dingtalk",
            event_id="e1",
            conversation={"id": "c1", "name": "群"},
            sender={"id": "u1", "name": "姚锋"},
            msg_type="text",
            content={"text": "hi"},
            reply_context={"session_webhook": "https://x/y", "expires_at": 1765000000},
        )
        self.assertTrue(store.insert_message(msg))
        loaded = store.get_message(msg["id"])
        self.assertEqual("https://x/y", loaded["reply_context"]["session_webhook"])
        self.assertEqual(1765000000, loaded["reply_context"]["expires_at"])

    def test_old_database_gets_column_added(self):
        """老库没有 reply_context 列，init_db 要能补上且不丢已有数据。"""
        legacy_path = os.path.join(self._tmp.name, "legacy.db")
        conn = sqlite3.connect(legacy_path)
        conn.executescript(
            """
            CREATE TABLE messages (
                id TEXT PRIMARY KEY, platform TEXT NOT NULL, event_id TEXT NOT NULL,
                conversation_id TEXT NOT NULL, conversation_name TEXT,
                sender_id TEXT NOT NULL, sender_name TEXT NOT NULL,
                msg_type TEXT NOT NULL, content TEXT NOT NULL, reply_to TEXT,
                status TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                UNIQUE (platform, event_id)
            );
            INSERT INTO messages VALUES (
                'm1', 'dingtalk', 'e1', 'c1', '群', 'u1', '姚锋', 'text',
                '{"text":"旧消息"}', NULL, 'stored', 1,
                '2026-12-01 10:00:00', '2026-12-01 10:00:00'
            );
            """
        )
        conn.commit()
        conn.close()

        config.DB_PATH = legacy_path
        store.init_db()
        loaded = store.get_message("m1")
        self.assertEqual("旧消息", loaded["content"]["text"])
        self.assertEqual({}, loaded["reply_context"])


class DingTalkSendOrderTest(unittest.TestCase):
    def setUp(self):
        self._orig = dict(config.DINGTALK)
        self._orig_mode = config.MODE
        config.MODE = "real"

    def tearDown(self):
        config.DINGTALK.clear()
        config.DINGTALK.update(self._orig)
        config.MODE = self._orig_mode

    def test_valid_session_webhook_is_used_first(self):
        """凭证有效时必须走原会话，不能先发私聊。"""
        calls = []

        def fake_post(url, body, headers=None):
            calls.append((url, body))
            return {"errcode": 0, "processQueryKey": "pq-1"}

        with mock.patch.object(DingTalkAdapter, "_post_json", staticmethod(fake_post)):
            result = DingTalkAdapter().send(
                "cid-group-1", "text", {"text": "群里回你"},
                context={"session_webhook": "https://session/abc",
                         "expires_at": int(time.time()) + 3600},
            )

        self.assertTrue(result["ok"])
        self.assertEqual("session", result["channel"])
        self.assertEqual("https://session/abc", calls[0][0])
        self.assertEqual("群里回你", calls[0][1]["text"]["content"])

    def test_expired_session_webhook_falls_back_to_single_chat(self):
        """过期凭证不要硬发，直接降级到机器人单聊。"""
        config.DINGTALK["default_user_id"] = "023519171132751217"
        urls = []

        def fake_post(url, body, headers=None):
            urls.append(url)
            return {"processQueryKey": "pq-2"}

        adapter = DingTalkAdapter()
        with mock.patch.object(adapter, "_get_app_token", return_value="tok"), \
                mock.patch.object(DingTalkAdapter, "_post_json", staticmethod(fake_post)):
            result = adapter.send(
                "cid-group-1", "text", {"text": "私聊回你"},
                context={"session_webhook": "https://session/abc",
                         "expires_at": int(time.time()) - 10},
            )

        self.assertTrue(result["ok"])
        self.assertEqual("single", result["channel"])
        self.assertTrue(urls and "batchSend" in urls[0])


class WeComSendOrderTest(unittest.TestCase):
    def setUp(self):
        self._orig = dict(config.WECOM)
        self._orig_mode = config.MODE
        config.MODE = "real"

    def tearDown(self):
        config.WECOM.clear()
        config.WECOM.update(self._orig)
        config.MODE = self._orig_mode

    def test_app_message_used_when_secret_and_sender_known(self):
        """配了应用 Secret 就按人回应用消息，别把回复灌进群。"""
        config.WECOM["corp_secret"] = "secret"
        config.WECOM["agent_id"] = "1000002"
        config.WECOM["webhook_url"] = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=k"
        calls = []

        def fake_post(url, body):
            calls.append((url, body))
            return {"errcode": 0, "msgid": "m-1"}

        adapter = WeComAdapter()
        with mock.patch.object(adapter, "_get_token", return_value="tok"), \
                mock.patch.object(WeComAdapter, "_post_json", staticmethod(fake_post)):
            result = adapter.send(
                "YaoFeng", "text", {"text": "你问的已处理"},
                context={"from_user": "YaoFeng"},
            )

        self.assertTrue(result["ok"])
        self.assertEqual("app", result["channel"])
        self.assertIn("/message/send", calls[0][0])
        self.assertEqual("YaoFeng", calls[0][1]["touser"])
        self.assertEqual("1000002", calls[0][1]["agentid"])

    def test_webhook_used_when_no_corp_secret(self):
        """没配 Secret 时保持原行为：走群机器人，不能静默失败。"""
        config.WECOM["corp_secret"] = ""
        config.WECOM["webhook_url"] = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=k"

        with mock.patch.object(WeComAdapter, "_post_json",
                               staticmethod(lambda url, body: {"errcode": 0})):
            result = WeComAdapter().send(
                "YaoFeng", "text", {"text": "回群里"},
                context={"from_user": "YaoFeng"},
            )

        self.assertTrue(result["ok"])
        self.assertEqual("webhook", result["channel"])


class ReplyStateTest(unittest.TestCase):
    """直接点回复（没先点「标记已处理」）不能 409。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_db = config.DB_PATH
        self._orig_mode = config.MODE
        config.MODE = "mock"
        config.DB_PATH = os.path.join(self._tmp.name, "reply_state.db")
        store.init_db()

    def tearDown(self):
        config.DB_PATH = self._orig_db
        config.MODE = self._orig_mode
        self._tmp.cleanup()

    def _new_message(self):
        from adapters import mock_feed
        from core import service
        result = service.receive("dingtalk", mock_feed.make_event("dingtalk"),
                                 {}, preparsed=True, trusted=True)
        return result["message_id"]

    def test_reply_from_stored_auto_advances(self):
        from core import service
        message_id = self._new_message()
        sent = {"ok": True, "platform_msg_id": "x", "error": "", "channel": "mock"}

        with mock.patch.object(service.ADAPTERS["dingtalk"], "send", return_value=sent):
            result = service.reply(message_id, "直接回复")

        self.assertEqual("replied", result["result"])
        traces = [t["status"] for t in store.get_traces(message_id)]
        # 展示、处理两步要自动补上，用户在流水线里能看到它们确实发生过
        self.assertIn("displayed", traces)
        self.assertIn("processed", traces)

    def test_reply_from_dead_is_still_rejected(self):
        """终态不能被这条便利规则顺手放开。"""
        from core import service, state_machine
        message_id = self._new_message()
        store.transition(message_id, "displayed")
        store.transition(message_id, "processed")
        store.transition(message_id, "replying")
        store.transition(message_id, "send_failed")
        store.transition(message_id, "dead")
        with self.assertRaises(state_machine.IllegalTransition):
            service.reply(message_id, "死信之后不能再回")

    def test_replied_message_cannot_be_replied_again(self):
        """已经发过回复的消息不能再点一次回复，后端要给出人话提示。"""
        from core import service, state_machine
        message_id = self._new_message()
        sent = {"ok": True, "platform_msg_id": "x", "error": "", "channel": "mock"}

        with mock.patch.object(service.ADAPTERS["dingtalk"], "send", return_value=sent):
            service.reply(message_id, "第一次回复")

        with self.assertRaises(state_machine.IllegalTransition) as ctx:
            service.reply(message_id, "第二次回复")
        self.assertIn("不能再重复回复", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
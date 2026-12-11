"""微信式会话收件箱的单元测试。

这里盯的是三件容易做错的事：
1. 一个用户收到很多人的消息时，能不能按人分成不同会话，而不是糊成一条流；
2. 「打开会话」是不是真的把未读清掉，且不影响已处理/已回复的状态；
3. 回复回到的是发信人本人，回完之后还能不能接着聊（继续对话不报 409）。
"""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
from core import schema, service, store  # noqa: E402


def _message(platform="wecom", sender_id="YaoFeng", sender_name="YaoFeng",
             conversation_id=None, conversation_name=None, text="在吗", event_id=None,
             chat_type=None):
    conversation = {"id": conversation_id or sender_id, "name": conversation_name or sender_id}
    if chat_type:
        conversation["chat_type"] = chat_type
    return schema.make_message(
        platform=platform,
        event_id=event_id or f"evt-{sender_id}-{text}",
        conversation=conversation,
        sender={"id": sender_id, "name": sender_name},
        msg_type="text",
        content={"text": text},
        reply_context={"from_user": sender_id},
    )


class ConversationInboxTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_db = config.DB_PATH
        self._orig_mode = config.MODE
        config.MODE = "mock"
        config.DB_PATH = os.path.join(self._tmp.name, "conv.db")
        store.init_db()

    def tearDown(self):
        config.DB_PATH = self._orig_db
        config.MODE = self._orig_mode
        self._tmp.cleanup()

    def _receive(self, message):
        result = service.receive(message["platform"], message, {}, preparsed=True, trusted=True)
        self.assertEqual("accepted", result["result"])
        return result["message_id"]

    def test_many_senders_become_many_conversations(self):
        """三个人分别发消息，会话列表应该是三个人，而不是三条孤立的消息。"""
        for name in ("陈晨", "刘洋", "赵敏"):
            self._receive(_message(sender_id=f"u_{name}", sender_name=name))

        conversations = service.list_conversations()
        self.assertEqual(3, len(conversations))
        self.assertEqual({"陈晨", "刘洋", "赵敏"}, {c["name"] for c in conversations})
        for conv in conversations:
            self.assertFalse(conv["is_group"])
            self.assertEqual(1, conv["unread"])

    def test_group_conversation_keeps_group_name(self):
        """同一个群 ID 下两个人说话，仍是一个群会话，不能按人拆成两个。"""
        self._receive(_message(sender_id="u1", sender_name="陈晨",
                               conversation_id="cid_ops", conversation_name="运维值班"))
        self._receive(_message(sender_id="u2", sender_name="王磊",
                               conversation_id="cid_ops", conversation_name="运维值班"))

        conversations = service.list_conversations()
        self.assertEqual(1, len(conversations))
        self.assertTrue(conversations[0]["is_group"])
        self.assertEqual("运维值班", conversations[0]["name"])
        self.assertEqual(2, conversations[0]["total"])

    def test_explicit_direct_overrides_heuristic(self):
        """飞书式会话：oc_ 会话 ID、ou_ 发信人，启发式本来会误判成群；显式 direct 必须优先。"""
        self._receive(_message(
            platform="feishu", sender_id="ou_1", sender_name="张三",
            conversation_id="oc_chat", conversation_name="oc_chat",
            chat_type="direct", text="单聊别标成群",
        ))
        conv = service.list_conversations()[0]
        self.assertFalse(conv["is_group"])

    def test_explicit_group_overrides_heuristic(self):
        """同样的 ID 形态，显式 group 必须判成群聊，不能被启发式拉回单聊。"""
        self._receive(_message(
            platform="feishu", sender_id="ou_1", sender_name="张三",
            conversation_id="oc_group", conversation_name="产品群",
            chat_type="group", text="群里@机器人",
        ))
        conv = service.list_conversations()[0]
        self.assertTrue(conv["is_group"])

    def test_open_conversation_clears_unread_only(self):
        """打开会话只把未读推进到已展示，已经回过的消息状态不能被改。"""
        first = self._receive(_message(text="第一条"))
        sent = {"ok": True, "platform_msg_id": "x", "error": "", "channel": "mock"}
        with mock.patch.object(service.ADAPTERS["wecom"], "send", return_value=sent):
            service.reply(first, "收到")

        self._receive(_message(text="第二条", event_id="evt-2"))
        self.assertEqual(1, service.list_conversations()[0]["unread"])

        service.mark_conversation_read("wecom", "YaoFeng")
        conv = service.list_conversations()[0]
        self.assertEqual(0, conv["unread"])
        self.assertEqual("replied", store.get_message(first)["status"])

    def test_thread_merges_both_directions(self):
        """聊天窗口要能看到「他说的」和「我说的」，按时间排在一起。"""
        message_id = self._receive(_message(text="下午的评审改到三点"))
        sent = {"ok": True, "platform_msg_id": "m-1", "error": "", "channel": "app"}
        with mock.patch.object(service.ADAPTERS["wecom"], "send", return_value=sent):
            service.reply(message_id, "收到，三点我准时到")

        thread = service.conversation_thread("wecom", "YaoFeng")
        kinds = [e["kind"] for e in thread["events"]]
        self.assertEqual(["in", "out"], kinds)
        self.assertEqual("收到，三点我准时到", thread["events"][1]["reply"]["text"])
        self.assertEqual(1, thread["events"][0]["reply_count"])

    def test_send_again_after_replied_goes_followup(self):
        """回完还能接着说一句，走 followup，不碰状态机也不报 409。"""
        message_id = self._receive(_message(text="合同寄出了吗"))
        sent = {"ok": True, "platform_msg_id": "m-2", "error": "", "channel": "app"}
        with mock.patch.object(service.ADAPTERS["wecom"], "send", return_value=sent):
            first = service.send_in_conversation("wecom", "YaoFeng", "已经寄出")
            second = service.send_in_conversation("wecom", "YaoFeng", "快递单号稍后发你")

        self.assertEqual("reply", first["mode"])
        self.assertEqual("replied", first["result"])
        self.assertEqual("followup", second["mode"])
        self.assertEqual("replied", second["result"])

        events = service.conversation_thread("wecom", "YaoFeng")["events"]
        self.assertEqual(["in", "out", "out"], [e["kind"] for e in events])

    def test_followup_failure_does_not_write_outbound(self):
        """发不出去就别记「我说过」，否则界面上会出现一条根本没送达的消息。"""
        message_id = self._receive(_message(text="测试"))
        sent = {"ok": True, "platform_msg_id": "m-3", "error": "", "channel": "app"}
        with mock.patch.object(service.ADAPTERS["wecom"], "send", return_value=sent):
            service.send_in_conversation("wecom", "YaoFeng", "先回一句")

        failed = {"ok": False, "platform_msg_id": "", "error": "平台不可用"}
        # 重试间隔压到毫秒级，测试不必真等 7 秒
        with mock.patch.object(config, "RETRY_BASE_DELAY", 0.001), \
                mock.patch.object(service.ADAPTERS["wecom"], "send", return_value=failed):
            result = service.send_in_conversation("wecom", "YaoFeng", "发不出去的话")

        self.assertEqual("followup", result["mode"])
        self.assertEqual("failed", result["result"])
        events = service.conversation_thread("wecom", "YaoFeng")["events"]
        self.assertEqual(["in", "out"], [e["kind"] for e in events])
        self.assertNotIn("发不出去的话", [e["reply"]["text"] for e in events if e["kind"] == "out"])


class MockSenderInboxTest(unittest.TestCase):
    """「以同事身份发一条」这个演示入口：换个名字就多一个会话，同名只累加。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_db = config.DB_PATH
        self._orig_mode = config.MODE
        config.MODE = "mock"
        config.DB_PATH = os.path.join(self._tmp.name, "mock_inbox.db")
        store.init_db()

    def tearDown(self):
        config.DB_PATH = self._orig_db
        config.MODE = self._orig_mode
        self._tmp.cleanup()

    def test_each_sender_gets_own_conversation(self):
        service.receive_mock("dingtalk", sender_name="孙悦", text="报表我发你了")
        service.receive_mock("dingtalk", sender_name="郑凯", text="明早的会改到十点")

        convs = service.list_conversations(platform="dingtalk")
        names = sorted(c["name"] for c in convs)
        self.assertEqual(["孙悦", "郑凯"], names)
        for conv in convs:
            self.assertFalse(conv["is_group"])
            self.assertEqual(1, conv["unread"])

    def test_same_sender_stays_in_one_conversation(self):
        first = service.receive_mock("wecom", sender_name="赵敏", text="在吗")
        service.receive_mock("wecom", sender_name="赵敏", text="刚那条忽略，我看错了")

        self.assertEqual("mock_赵敏", first["conversation"]["id"])
        convs = service.list_conversations(platform="wecom")
        self.assertEqual(1, len(convs))
        self.assertEqual(2, convs[0]["total"])
        self.assertEqual("刚那条忽略，我看错了", convs[0]["preview"])

    def test_text_and_platform_are_honoured(self):
        result = service.receive_mock("feishu", sender_name="张颖", text="设计稿改好了")
        message = store.get_message(result["message_id"])
        self.assertEqual("feishu", message["platform"])
        self.assertEqual("设计稿改好了", message["content"]["text"])
        self.assertEqual("张颖", message["conversation"]["name"])

    def test_blank_text_falls_back_to_placeholder(self):
        result = service.receive_mock("dingtalk", sender_name="李工", text="   ")
        message = store.get_message(result["message_id"])
        self.assertTrue(message["content"]["text"])


class DingTalkTargetTest(unittest.TestCase):
    """钉钉的回复必须回到发信人本人，不能永远发给配置里的默认收件人。"""

    def setUp(self):
        self._orig = dict(config.DINGTALK)
        self._orig_mode = config.MODE
        config.MODE = "real"
        config.DINGTALK["default_user_id"] = "default-user"

    def tearDown(self):
        config.DINGTALK.clear()
        config.DINGTALK.update(self._orig)
        config.MODE = self._orig_mode

    def test_single_chat_uses_sender_from_context(self):
        from adapters.dingtalk import DingTalkAdapter

        bodies = []

        def fake_post(url, body, headers=None):
            bodies.append(body)
            return {"processQueryKey": "pq"}

        adapter = DingTalkAdapter()
        with mock.patch.object(adapter, "_get_app_token", return_value="tok"), \
                mock.patch.object(DingTalkAdapter, "_post_json", staticmethod(fake_post)):
            adapter.send("cid-1", "text", {"text": "回给发信人"},
                         context={"from_user": "staff-2"})

        self.assertTrue(bodies)
        self.assertEqual(["staff-2"], bodies[0]["userIds"])

    def test_parse_keeps_staff_id_for_reply(self):
        from adapters.dingtalk import DingTalkAdapter

        message = DingTalkAdapter().parse({
            "msgId": "m-1",
            "senderNick": "陈晨",
            "senderId": "$:LWCP_v1:$encrypted",
            "senderStaffId": "staff-9",
            "conversationId": "cid-9",
            "conversationType": "1",
            "text": {"content": "在吗"},
        })
        self.assertEqual("staff-9", message["reply_context"]["from_user"])
        self.assertEqual("陈晨", message["conversation"]["name"])


class DirectStartTest(unittest.TestCase):
    """主动发起私聊：无历史会话也能按人发出，且纯出站会话要进收件箱列表。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_db = config.DB_PATH
        self._orig_mode = config.MODE
        config.MODE = "mock"
        config.DB_PATH = os.path.join(self._tmp.name, "direct.db")
        store.init_db()

    def tearDown(self):
        config.DB_PATH = self._orig_db
        config.MODE = self._orig_mode
        self._tmp.cleanup()

    def test_start_direct_creates_outbound_conversation(self):
        sent = {"ok": True, "platform_msg_id": "om-1", "error": "", "channel": "app"}
        with mock.patch.object(service.ADAPTERS["feishu"], "send", return_value=sent):
            res = service.start_direct("feishu", "ou_new", "新人", "你好")
        self.assertEqual("replied", res["result"])

        convs = service.list_conversations()
        direct = [c for c in convs if c["conversation_id"] == "ou_new"]
        self.assertEqual(1, len(direct))
        self.assertFalse(direct[0]["is_group"])
        self.assertEqual("out", direct[0]["preview_kind"])
        self.assertEqual("新人", direct[0]["name"])

    def test_start_direct_failure_returns_failed(self):
        failed = {"ok": False, "platform_msg_id": "", "error": "平台不可用"}
        with mock.patch.object(service.ADAPTERS["dingtalk"], "send", return_value=failed):
            res = service.start_direct("dingtalk", "staff-1", "老王", "在吗")
        self.assertEqual("failed", res["result"])
        self.assertIn("平台不可用", res["error"])

    def test_start_direct_requires_receiver(self):
        with self.assertRaises(service.ReceiveError):
            service.start_direct("wecom", "", "", "hi")

    def test_start_direct_requires_text(self):
        with self.assertRaises(service.ReceiveError):
            service.start_direct("wecom", "YaoFeng", "姚锋", "   ")


if __name__ == "__main__":
    unittest.main()
"""适配器测试：验签和签名生成。

这两个地方都不发网络请求，纯算签名，所以可以放心在单测里跑。
真正发消息的路径用临时脚本打真接口验证过（见 docs 里的接入指南）。
"""

import base64
import hashlib
import hmac
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
from adapters.dingtalk import DingTalkAdapter  # noqa: E402
from adapters.feishu import FeishuAdapter  # noqa: E402
from adapters.wecom import WeComAdapter  # noqa: E402


def dingtalk_sign(secret: str, timestamp: str) -> str:
    """按钉钉文档的算法算一遍，用来对拍。

    stringToSign = timestamp + "\n" + secret，再 HmacSHA256 → Base64。
    """
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(secret.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


class DingTalkVerifyTest(unittest.TestCase):
    def test_mock_mode_always_passes(self):
        with mock.patch.object(config, "MODE", "mock"):
            self.assertTrue(DingTalkAdapter().verify({}, {}))

    def test_real_mode_without_secret_rejects(self):
        """没有 app_secret 就没有可比对的密钥，必须拒，不能默认放行。"""
        with mock.patch.object(config, "MODE", "real"), \
                mock.patch.dict(config.DINGTALK, {"app_secret": ""}, clear=False):
            self.assertFalse(DingTalkAdapter().verify({"text": {"content": "x"}}, {}))

    def test_real_mode_without_sign_rejects(self):
        with mock.patch.object(config, "MODE", "real"), \
                mock.patch.dict(config.DINGTALK, {"app_secret": "s3cret"}, clear=False):
            self.assertFalse(DingTalkAdapter().verify({}, {"timestamp": str(int(time.time() * 1000))}))

    def test_correct_signature_passes(self):
        timestamp = str(int(time.time() * 1000))
        headers = {"timestamp": timestamp, "sign": dingtalk_sign("s3cret", timestamp)}
        with mock.patch.object(config, "MODE", "real"), \
                mock.patch.dict(config.DINGTALK, {"app_secret": "s3cret"}, clear=False):
            self.assertTrue(DingTalkAdapter().verify({"text": {"content": "hi"}}, headers))

    def test_wrong_signature_rejects(self):
        timestamp = str(int(time.time() * 1000))
        headers = {"timestamp": timestamp, "sign": dingtalk_sign("wrong-secret", timestamp)}
        with mock.patch.object(config, "MODE", "real"), \
                mock.patch.dict(config.DINGTALK, {"app_secret": "s3cret"}, clear=False):
            self.assertFalse(DingTalkAdapter().verify({"text": {"content": "hi"}}, headers))

    def test_stale_timestamp_rejects(self):
        """签名是对的，但时间戳太久远——抓包重放必须被挡。"""
        old = str(int((time.time() - 3 * 24 * 3600) * 1000))
        headers = {"timestamp": old, "sign": dingtalk_sign("s3cret", old)}
        with mock.patch.object(config, "MODE", "real"), \
                mock.patch.dict(config.DINGTALK, {"app_secret": "s3cret"}, clear=False):
            self.assertFalse(DingTalkAdapter().verify({"text": {"content": "hi"}}, headers))

    def test_header_lookup_is_case_insensitive(self):
        """Flask 给的是 EnvironHeaders，测试里给 dict，两种都得取到。"""
        timestamp = str(int(time.time() * 1000))
        headers = {"Timestamp": timestamp, "SIGN": dingtalk_sign("s3cret", timestamp)}
        with mock.patch.object(config, "MODE", "real"), \
                mock.patch.dict(config.DINGTALK, {"app_secret": "s3cret"}, clear=False):
            self.assertTrue(DingTalkAdapter().verify({"text": {"content": "hi"}}, headers))

    def test_webhook_secret_signature_passes(self):
        """群自定义机器人 Outgoing 用 SEC 加签密钥验签，应优先放行。"""
        timestamp = str(int(time.time() * 1000))
        headers = {"timestamp": timestamp, "sign": dingtalk_sign("SEC-outgoing", timestamp)}
        with mock.patch.object(config, "MODE", "real"), \
                mock.patch.dict(config.DINGTALK, {"webhook_secret": "SEC-outgoing", "app_secret": ""}, clear=False):
            self.assertTrue(DingTalkAdapter().verify({"text": {"content": "hi"}}, headers))


class DingTalkSignUrlTest(unittest.TestCase):
    BASE = "https://oapi.dingtalk.com/robot/send?access_token=test-token"

    def test_no_secret_keeps_url_untouched(self):
        with mock.patch.dict(config.DINGTALK, {"webhook_secret": ""}, clear=False):
            self.assertEqual(DingTalkAdapter._sign_url(self.BASE), self.BASE)

    def test_secret_appends_timestamp_and_sign(self):
        with mock.patch.dict(config.DINGTALK, {"webhook_secret": "SECtest"}, clear=False):
            url = DingTalkAdapter._sign_url(self.BASE)
        self.assertIn("timestamp=", url)
        self.assertIn("sign=", url)
        self.assertTrue(url.startswith(self.BASE + "&"))
        # base64 里的 + / = 必须被 URL 编码，否则会被当成参数分隔符
        sign_part = url.split("sign=", 1)[1]
        self.assertNotIn("+", sign_part)
        self.assertNotIn("/", sign_part)


class FeishuVerifyTest(unittest.TestCase):
    def test_mock_mode_always_passes(self):
        with mock.patch.object(config, "MODE", "mock"):
            self.assertTrue(FeishuAdapter().verify({}, {}))

    def test_real_mode_without_token_rejects(self):
        with mock.patch.object(config, "MODE", "real"), \
                mock.patch.dict(config.FEISHU, {"verification_token": ""}, clear=False):
            self.assertFalse(FeishuAdapter().verify({"header": {"token": "x"}}, {}))

    def test_matching_token_passes(self):
        """2.0 版本把 token 放在 header 里。"""
        with mock.patch.object(config, "MODE", "real"), \
                mock.patch.dict(config.FEISHU, {"verification_token": "tok-123"}, clear=False):
            self.assertTrue(FeishuAdapter().verify({"header": {"token": "tok-123"}}, {}))

    def test_legacy_token_location_passes(self):
        """1.0 版本放在顶层，兼容。"""
        with mock.patch.object(config, "MODE", "real"), \
                mock.patch.dict(config.FEISHU, {"verification_token": "tok-123"}, clear=False):
            self.assertTrue(FeishuAdapter().verify({"token": "tok-123"}, {}))

    def test_wrong_token_rejects(self):
        with mock.patch.object(config, "MODE", "real"), \
                mock.patch.dict(config.FEISHU, {"verification_token": "tok-123"}, clear=False):
            self.assertFalse(FeishuAdapter().verify({"header": {"token": "tok-456"}}, {}))


class ChatTypeParseTest(unittest.TestCase):
    """适配器要把平台权威的单聊/群聊类型解析进会话，供收件箱区分展示。"""

    def test_feishu_p2p_is_direct(self):
        msg = FeishuAdapter().parse({
            "header": {"event_id": "e1"},
            "event": {"message": {"chat_id": "oc_1", "chat_type": "p2p",
                                  "msg_type": "text", "content": '{"text":在吗"}'},
                      "sender": {"sender_id": {"open_id": "ou_1"}}},
        })
        self.assertEqual("direct", msg["conversation"]["chat_type"])

    def test_feishu_group_is_group(self):
        msg = FeishuAdapter().parse({
            "header": {"event_id": "e2"},
            "event": {"message": {"chat_id": "oc_g", "chat_type": "group",
                                  "msg_type": "text", "content": '{"text":群里@我}'},
                      "sender": {"sender_id": {"open_id": "ou_2"}}},
        })
        self.assertEqual("group", msg["conversation"]["chat_type"])

    def test_dingtalk_type_one_is_direct(self):
        msg = DingTalkAdapter().parse({
            "msgId": "m1", "senderNick": "姚锋", "senderStaffId": "staff-1",
            "conversationId": "cid-1", "conversationType": "1",
            "text": {"content": "在吗"},
        })
        self.assertEqual("direct", msg["conversation"]["chat_type"])

    def test_dingtalk_type_two_is_group(self):
        msg = DingTalkAdapter().parse({
            "msgId": "m2", "senderNick": "姚锋", "senderStaffId": "staff-1",
            "conversationId": "cid-g", "conversationTitle": "测试群", "conversationType": "2",
            "text": {"content": "群里回我"},
        })
        self.assertEqual("group", msg["conversation"]["chat_type"])

    def test_dingtalk_outgoing_falls_back_to_at_users_staff_id(self):
        """Outgoing 消息体缺 senderStaffId 时，从 atUsers 首位取工号兜底。"""
        msg = DingTalkAdapter().parse({
            "msgId": "m3", "senderNick": "姚锋",
            "conversationId": "cid-out", "conversationTitle": "外部群", "conversationType": "2",
            "atUsers": [{"dingtalkId": "dt-x", "staffId": "staff-at-2"}],
            "sessionWebhook": "https://oapi.dingtalk.com/robot/sendBySession?session=abc",
            "sessionWebhookExpiredTime": 1708332604316,
            "text": {"content": "@机器人 出站兜底"},
        })
        self.assertEqual("staff-at-2", msg["reply_context"]["from_user"])
        self.assertEqual("https://oapi.dingtalk.com/robot/sendBySession?session=abc",
                         msg["reply_context"]["session_webhook"])
        self.assertEqual("group", msg["conversation"]["chat_type"])

    def test_wecom_without_chatid_is_direct(self):
        msg = WeComAdapter().parse({
            "msgid": "wm-1", "from_user": "YaoFeng",
            "msgtype": "text", "content": "收到请回复",
        })
        self.assertEqual("direct", msg["conversation"]["chat_type"])

    def test_wecom_with_chatid_is_group(self):
        msg = WeComAdapter().parse({
            "msgid": "wm-2", "from_user": "YaoFeng", "chatid": "wr_group_1",
            "msgtype": "text", "content": "群里的消息",
        })
        self.assertEqual("group", msg["conversation"]["chat_type"])


class FeishuSendIdTest(unittest.TestCase):
    """飞书出站收件人类型：标记按人就用 open_id，否则按会话 chat_id。

    setUp 里必须自己把 MODE 钉成 real：默认值取决于运行环境有没有 .env。
    本机开发目录有 .env（real）能过，干净 Linux 上没有 .env 就是 mock，
    send() 会在 mock 分支直接返回，_post 根本不被调用，断言随之 KeyError。
    """

    def setUp(self):
        self._orig_webhook = config.FEISHU.get("webhook_url", "")
        self._orig_mode = config.MODE
        config.FEISHU["webhook_url"] = ""
        config.MODE = "real"

    def tearDown(self):
        config.FEISHU["webhook_url"] = self._orig_webhook
        config.MODE = self._orig_mode

    def _capture(self):
        captured = {}

        def fake_post(url, body, headers=None):
            captured["url"] = url
            captured["body"] = body
            return {"code": 0, "data": {"message_id": "om_1"}}
        return captured, fake_post

    def test_open_id_when_flagged(self):
        adapter = FeishuAdapter()
        captured, fake_post = self._capture()
        with mock.patch.object(adapter, "_get_token", return_value="tok"), \
                mock.patch.object(FeishuAdapter, "_post", staticmethod(fake_post)):
            res = adapter.send("ou_x", "text", {"text": "hi"},
                               context={"from_user": "ou_x", "receiver_type": "open_id"})
        self.assertTrue(res["ok"])
        self.assertIn("receive_id_type=open_id", captured["url"])
        self.assertEqual("ou_x", captured["body"]["receive_id"])

    def test_default_chat_id(self):
        adapter = FeishuAdapter()
        captured, fake_post = self._capture()
        with mock.patch.object(adapter, "_get_token", return_value="tok"), \
                mock.patch.object(FeishuAdapter, "_post", staticmethod(fake_post)):
            res = adapter.send("oc_chat", "text", {"text": "hi"})
        self.assertTrue(res["ok"])
        self.assertIn("receive_id_type=chat_id", captured["url"])
        self.assertEqual("oc_chat", captured["body"]["receive_id"])


if __name__ == "__main__":
    unittest.main()

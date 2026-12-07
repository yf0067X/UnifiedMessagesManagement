"""企业微信适配器的测试。

重点钉三件事：
    1. 明文 JSON 两种写法都能解析，加密回调要明确报错而不是编消息；
    2. 验签算法和官方一致（sha1(sort(token, timestamp, nonce, encrypt))）；
    3. 发送的三条通道（webhook / mock / 应用消息）各自走对分支。

不联网：所有 HTTP 都被替换成假返回。
"""

import hashlib
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module  # noqa: E402
import config  # noqa: E402
from adapters.wecom import WeComAdapter  # noqa: E402


class WeComParseTest(unittest.TestCase):
    def setUp(self):
        self.adapter = WeComAdapter()

    def test_parse_nested_json(self):
        message = self.adapter.parse({
            "msgid": "msg_001",
            "from": {"userid": "zhangsan", "name": "张三"},
            "chatid": "wr_customer_a",
            "chatname": "客户对接群",
            "msgtype": "text",
            "text": {"content": "验收时间改到周四"},
        })
        self.assertEqual("wecom", message["platform"])
        self.assertEqual("msg_001", message["event_id"])
        self.assertEqual("客户对接群", message["conversation"]["name"])
        self.assertEqual("张三", message["sender"]["name"])
        self.assertEqual("验收时间改到周四", message["content"]["text"])

    def test_parse_flat_json(self):
        message = self.adapter.parse({
            "msg_id": "msg_002",
            "sender_id": "lisi",
            "sender_name": "李四",
            "chat_id": "wr_hr",
            "content": "材料收到了",
        })
        self.assertEqual("msg_002", message["event_id"])
        self.assertEqual("李四", message["sender"]["name"])
        self.assertEqual("材料收到了", message["content"]["text"])

    def test_parse_file_message(self):
        message = self.adapter.parse({
            "msgid": "msg_003",
            "from": {"userid": "wangwu"},
            "msgtype": "file",
            "text": {"file_name": "合同.pdf", "media_id": "media_1"},
        })
        self.assertEqual("file", message["msg_type"])
        self.assertEqual("合同.pdf", message["content"]["file_name"])

    def test_encrypted_payload_raises(self):
        """官方加密回调还没支持，必须明确报错，不能假装解析成功。"""
        with self.assertRaises(ValueError):
            self.adapter.parse({"encrypt": "abc123", "msg_signature": "sig"})


class WeComVerifyTest(unittest.TestCase):
    def setUp(self):
        self.adapter = WeComAdapter()
        self._orig = {"MODE": config.MODE, "WECOM": dict(config.WECOM)}

    def tearDown(self):
        config.MODE = self._orig["MODE"]
        config.WECOM = self._orig["WECOM"]

    def test_mock_mode_always_true(self):
        config.MODE = "mock"
        self.assertTrue(self.adapter.verify({}, {}))

    def test_real_mode_without_token_rejects(self):
        config.MODE = "real"
        config.WECOM = dict(config.WECOM, token="")
        self.assertFalse(self.adapter.verify({"encrypt": "x"}, {"X-WECOM-Signature": "y"}))

    def _signed(self, token="tok", ts="1700000000", nonce="123456", encrypt="cipher"):
        raw = "".join(sorted([token, ts, nonce, encrypt]))
        sig = hashlib.sha1(raw.encode("utf-8")).hexdigest()
        payload = {"encrypt": encrypt, "msg_signature": sig, "timestamp": ts, "nonce": nonce}
        return payload

    def test_valid_signature_passes(self):
        config.MODE = "real"
        config.WECOM = dict(config.WECOM, token="tok")
        self.assertTrue(self.adapter.verify(self._signed(), {}))

    def test_tampered_signature_rejected(self):
        config.MODE = "real"
        config.WECOM = dict(config.WECOM, token="tok")
        payload = self._signed()
        payload["encrypt"] = "cipher2"
        self.assertFalse(self.adapter.verify(payload, {}))


class WeComSendTest(unittest.TestCase):
    def setUp(self):
        self.adapter = WeComAdapter()
        self._orig = {"MODE": config.MODE, "WECOM": dict(config.WECOM)}
        config.MODE = "mock"
        config.WECOM = dict(config.WECOM, webhook_url="")

    def tearDown(self):
        config.MODE = self._orig["MODE"]
        config.WECOM = self._orig["WECOM"]

    def test_mock_send_returns_fake_id(self):
        result = self.adapter.send("u1", "text", {"text": "收到"})
        self.assertTrue(result["ok"])
        self.assertTrue(result["platform_msg_id"].startswith("wm_mock_"))

    def test_webhook_send_success(self):
        config.WECOM = dict(config.WECOM, webhook_url="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=k")
        with mock.patch.object(WeComAdapter, "_post_json", return_value={"errcode": 0, "errmsg": "ok"}):
            result = self.adapter.send("c1", "text", {"text": "群里见"})
        self.assertTrue(result["ok"])

    def test_webhook_send_failure_keeps_error(self):
        config.WECOM = dict(config.WECOM, webhook_url="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=k")
        with mock.patch.object(WeComAdapter, "_post_json",
                               return_value={"errcode": 93000, "errmsg": "invalid webhook url"}):
            result = self.adapter.send("c1", "text", {"text": "发不出去"})
        self.assertFalse(result["ok"])
        self.assertIn("invalid webhook url", result["error"])

    def test_webhook_rejects_file(self):
        config.WECOM = dict(config.WECOM, webhook_url="https://example.com/hook")
        result = self.adapter.send("c1", "file", {"file_name": "a.pdf"})
        self.assertFalse(result["ok"])
        self.assertIn("只能发文本", result["error"])


class WeComEndToEndTest(unittest.TestCase):
    """走 Flask 接口，确认企业微信真的进了统一入口。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig = {"DB_PATH": config.DB_PATH, "MODE": config.MODE}
        config.DB_PATH = os.path.join(self._tmp.name, "wecom.db")
        config.MODE = "mock"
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

    def test_mock_push_from_wecom(self):
        body = self.client.post("/api/mock/push", json={"platform": "wecom"}).get_json()
        self.assertEqual("accepted", body["result"])

        items = self.client.get("/api/messages?platform=wecom").get_json()["items"]
        self.assertTrue(items)
        self.assertTrue(all(item["platform"] == "wecom" for item in items))
        self.assertEqual("企业微信", items[0]["platform_label"])

    def test_mock_todo_from_wecom(self):
        body = self.client.post("/api/mock/todo",
                                json={"platform": "wecom", "title": "确认客户验收时间"}).get_json()
        self.assertEqual("accepted", body["result"])

        todos = self.client.get("/api/todos?platform=wecom&state=open").get_json()["items"]
        self.assertTrue(any(t["title"] == "确认客户验收时间" for t in todos))

    def test_overview_lists_three_platforms(self):
        body = self.client.get("/api/overview").get_json()
        names = [p["name"] for p in body["platforms"]]
        self.assertEqual(["feishu", "dingtalk", "wecom"], names)


if __name__ == "__main__":
    unittest.main()
"""接口层的防御性测试。

覆盖三类平时演示不容易撞上、但一撞就难看的问题：
    1. 参数写错（count 传字符串、平台名传错）不能变成 500；
    2. 模拟模式下没人验签，回调口默认要关着，别成为公开灌库的入口；
    3. 异常文案不能把内部 ID 直接甩给页面。

这些用例都跑 Flask 的 test_client，不起真实端口。
"""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module  # noqa: E402
import config  # noqa: E402
from core import service, store  # noqa: E402
from core.schema import make_message  # noqa: E402


class ApiTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig = {
            "DB_PATH": config.DB_PATH,
            "MODE": config.MODE,
            "ALLOW_UNSIGNED_WEBHOOK": config.ALLOW_UNSIGNED_WEBHOOK,
            "PARSE_FAILED_LIMIT": config.PARSE_FAILED_LIMIT,
            "WECOM": dict(config.WECOM),
        }
        config.DB_PATH = os.path.join(self._tmp.name, "api.db")
        config.MODE = "mock"
        config.ALLOW_UNSIGNED_WEBHOOK = False
        # 单测不能受开发机 .env 影响：清掉真实企微回调凭证，否则配了 Token 的机器上
        # mock 分支也会被要求真签名，测试就得跟着造密文。
        config.WECOM = {**config.WECOM, "token": "", "encoding_aes_key": "", "corp_id": ""}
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


class MockEndpointTest(ApiTestCase):
    """演示用的三个接口，参数错了要给 400，不能 500。"""

    def test_seed_rejects_non_numeric_count(self):
        resp = self.client.post("/api/mock/seed", json={"count": "abc"})
        self.assertEqual(400, resp.status_code)
        self.assertIn("整数", resp.get_json()["error"])

    def test_seed_rejects_out_of_range_count(self):
        resp = self.client.post("/api/mock/seed", json={"count": 999})
        self.assertEqual(400, resp.status_code)
        self.assertIn("1 到 50", resp.get_json()["error"])

    def test_seed_accepts_valid_count(self):
        resp = self.client.post("/api/mock/seed", json={"count": 3})
        self.assertEqual(200, resp.status_code)
        self.assertEqual(3, len(resp.get_json()["created"]))

    def test_push_unknown_platform_returns_400(self):
        """平台名写错（比如还没接的 weibo）是参数问题，不是服务器炸了。"""
        resp = self.client.post("/api/mock/push", json={"platform": "weibo"})
        self.assertEqual(400, resp.status_code)
        body = resp.get_json()
        self.assertEqual("verify", body["stage"])
        self.assertIn("未知平台", body["error"])

    def test_duplicate_unknown_platform_returns_400(self):
        resp = self.client.post("/api/mock/duplicate", json={"platform": "weibo"})
        self.assertEqual(400, resp.status_code)
        self.assertEqual("verify", resp.get_json()["stage"])


class WebhookGuardTest(ApiTestCase):
    """mock 模式下没有真实验签，回调口默认必须是关的。"""

    def test_unsigned_webhook_rejected_by_default(self):
        resp = self.client.post("/webhook/dingtalk", json={})
        self.assertEqual(403, resp.status_code)
        self.assertIn("UMM_ALLOW_UNSIGNED_WEBHOOK", resp.get_json()["msg"])

    def test_unsigned_webhook_allowed_when_switched_on(self):
        with mock.patch.object(config, "ALLOW_UNSIGNED_WEBHOOK", True):
            resp = self.client.post("/webhook/dingtalk", json={})
        self.assertEqual(200, resp.status_code)

    def test_url_verification_still_answers_in_mock_mode(self):
        """飞书配回调地址时发的校验请求不受开关影响，否则地址存不下来。"""
        resp = self.client.post("/webhook/feishu", json={"type": "url_verification", "challenge": "c-1"})
        self.assertEqual(200, resp.status_code)
        self.assertEqual("c-1", resp.get_json()["challenge"])


class ErrorMappingTest(ApiTestCase):
    """异常出口：固定文案 + 正确状态码，内部细节只进日志。"""

    def test_display_unknown_message_returns_404(self):
        resp = self.client.post("/api/messages/not-a-real-id/display")
        self.assertEqual(404, resp.status_code)
        body = resp.get_json()
        self.assertEqual("NOT_FOUND", body["code"])
        # 内部 ID 不该回显到页面上
        self.assertNotIn("not-a-real-id", body["error"])

    def test_illegal_transition_returns_409(self):
        """已入库的消息不能直接跳到已确认，状态机拒绝要走 409 而不是 500。"""
        service.seed_demo(1)
        message = store.list_messages(limit=1)[0]
        resp = self.client.post(f"/api/messages/{message['id']}/confirm")
        self.assertEqual(409, resp.status_code)
        self.assertEqual("ILLEGAL_TRANSITION", resp.get_json()["code"])

    def test_reply_to_unknown_message_returns_404(self):
        resp = self.client.post("/api/messages/nope/reply", json={"text": "在的"})
        self.assertEqual(404, resp.status_code)


class ParseFailedLimitTest(ApiTestCase):
    """解析失败的消息不能无限堆，超过上限就直接拒。"""

    def _broken_payload(self, event_id: str) -> dict:
        message = make_message(
            platform="feishu",
            event_id=event_id,
            conversation={"id": "c-1", "name": "测试会话"},
            sender={"id": "u-1", "name": "测试用户"},
            msg_type="text",
            content={},
        )
        return message

    def test_overflow_is_rejected(self):
        with mock.patch.object(config, "PARSE_FAILED_LIMIT", 1):
            first = service.receive("feishu", self._broken_payload("e-1"), {}, preparsed=True)
            second = service.receive("feishu", self._broken_payload("e-2"), {}, preparsed=True)

        self.assertEqual("parse_failed", first["result"])
        self.assertEqual("rejected", second["result"])
        self.assertEqual(1, len(store.list_messages(status="parse_failed")))


class MessageFilterTest(ApiTestCase):
    """列表筛选：状态单选、平台+状态组合，以及写错状态名不能 500。"""

    def test_status_filter_only_returns_that_status(self):
        service.seed_demo(5)
        first = store.list_messages(limit=1)[0]
        store.transition(first["id"], "displayed", "测试用")

        body = self.client.get("/api/messages?status=displayed").get_json()
        self.assertGreaterEqual(body["count"], 1)
        self.assertTrue(all(item["status"] == "displayed" for item in body["items"]))

    def test_platform_and_status_filter_combine(self):
        service.seed_demo(5)
        body = self.client.get("/api/messages?platform=feishu&status=stored").get_json()
        self.assertTrue(all(item["platform"] == "feishu" and item["status"] == "stored"
                            for item in body["items"]))

    def test_unknown_status_returns_empty_not_error(self):
        resp = self.client.get("/api/messages?status=not-a-status")
        self.assertEqual(200, resp.status_code)
        self.assertEqual(0, resp.get_json()["count"])


class DirectApiTest(ApiTestCase):
    """主动发起私聊接口：参数缺失给 400，成功返回 ok。"""

    def test_missing_receiver_is_400(self):
        resp = self.client.post("/api/conversations/direct", json={"platform": "feishu", "text": "hi"})
        self.assertEqual(400, resp.status_code)

    def test_missing_text_is_400(self):
        resp = self.client.post("/api/conversations/direct",
                                json={"platform": "feishu", "receiver_id": "ou_x", "text": ""})
        self.assertEqual(400, resp.status_code)

    def test_success_returns_ok(self):
        with mock.patch.object(service, "start_direct", return_value={
            "result": "replied", "channel": "app", "platform_msg_id": "om_1",
            "conversation": {"id": "ou_x", "name": "新人", "chat_type": "direct"},
        }):
            resp = self.client.post("/api/conversations/direct", json={
                "platform": "feishu", "receiver_id": "ou_x",
                "receiver_name": "新人", "text": "你好",
            })
        self.assertEqual(200, resp.status_code)
        body = resp.get_json()
        self.assertTrue(body["ok"])
        self.assertEqual("ou_x", body["conversation"]["id"])


if __name__ == "__main__":
    unittest.main()
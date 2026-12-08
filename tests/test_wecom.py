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
import urllib.parse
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

    def test_encrypted_payload_without_key_raises(self):
        """没配 EncodingAESKey 时收到加密回调必须明确报错，不能假装解析成功。"""
        with self.assertRaises(ValueError):
            self.adapter.parse({"encrypt": "abc123", "msg_signature": "sig"})


class WeComVerifyTest(unittest.TestCase):
    def setUp(self):
        self.adapter = WeComAdapter()
        self._orig = {"MODE": config.MODE, "WECOM": dict(config.WECOM)}

    def tearDown(self):
        config.MODE = self._orig["MODE"]
        config.WECOM = self._orig["WECOM"]

    def test_mock_mode_without_token_passes(self):
        """没配 Token 就无从验签，mock 模式放行，本地灌数据才方便。"""
        config.MODE = "mock"
        config.WECOM = dict(config.WECOM, token="")
        self.assertTrue(self.adapter.verify({}, {}))

    def test_mock_mode_with_token_requires_real_signature(self):
        """配了 Token 之后，哪怕跑 mock 模式也要按官方规则验签，公网口子不能裸奔。"""
        config.MODE = "mock"
        config.WECOM = dict(config.WECOM, token="tok")
        self.assertFalse(self.adapter.verify({}, {}))
        self.assertFalse(self.adapter.verify(self._signed(token="wrong"), {}))
        self.assertTrue(self.adapter.verify(self._signed(), {}))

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


class WeComTargetTest(unittest.TestCase):
    """真实模式下必须按人回，不能拿群机器人当兜底把私聊内容灌进群。"""

    def setUp(self):
        self.adapter = WeComAdapter()
        self._orig = {"MODE": config.MODE, "WECOM": dict(config.WECOM)}
        config.MODE = "real"
        config.WECOM = dict(config.WECOM, corp_secret="sec", agent_id="1000002",
                            webhook_url="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=k")

    def tearDown(self):
        config.MODE = self._orig["MODE"]
        config.WECOM = self._orig["WECOM"]

    def _patch(self, app_result, webhook_result=None):
        calls = {"app": [], "hook": []}

        def fake_app(user_id, text):
            calls["app"].append(user_id)
            return app_result

        def fake_hook(url, msg_type, content):
            calls["hook"].append(url)
            return webhook_result or {"ok": True, "platform_msg_id": "", "error": "", "channel": "webhook"}

        return calls, mock.patch.object(WeComAdapter, "_send_app_text", staticmethod(fake_app)), \
            mock.patch.object(WeComAdapter, "_send_by_webhook", staticmethod(fake_hook))

    def test_reply_goes_to_sender_not_group(self):
        calls, p1, p2 = self._patch({"ok": True, "platform_msg_id": "m", "error": "", "channel": "app"})
        with p1, p2:
            result = self.adapter.send("chat-1", "text", {"text": "回给本人"}, {"from_user": "YaoFeng"})
        self.assertEqual("app", result["channel"])
        self.assertEqual(["YaoFeng"], calls["app"])
        self.assertEqual([], calls["hook"])

    def test_old_message_without_from_user_uses_conversation_id(self):
        """老消息没存 from_user，应用回调的 conversation_id 就是 userid，还能按人回。"""
        calls, p1, p2 = self._patch({"ok": True, "platform_msg_id": "m", "error": "", "channel": "app"})
        with p1, p2:
            result = self.adapter.send("YaoFeng", "text", {"text": "兜底也要回给本人"}, {})
        self.assertEqual("app", result["channel"])
        self.assertEqual(["YaoFeng"], calls["app"])
        self.assertEqual([], calls["hook"])

    def test_app_failure_does_not_leak_into_group(self):
        """按人发失败就报错，别偷偷发到群机器人——用户会以为私聊发出去了。"""
        calls, p1, p2 = self._patch({"ok": False, "platform_msg_id": "", "error": "invalid userid"})
        with p1, p2:
            result = self.adapter.send("ghost", "text", {"text": "发不出去"}, {})
        self.assertFalse(result["ok"])
        self.assertIn("invalid userid", result["error"])
        self.assertEqual([], calls["hook"])

    def test_mock_mode_skips_real_app_channel(self):
        """模拟模式下不去打真实接口：那串 userid 是编的，白等一轮超时。"""
        config.MODE = "mock"
        calls, p1, p2 = self._patch({"ok": True, "platform_msg_id": "m", "error": "", "channel": "app"})
        with p1, p2:
            result = self.adapter.send("mock_孙悦", "text", {"text": "演示"}, {})
        self.assertEqual([], calls["app"])
        self.assertEqual("webhook", result["channel"])


class WeComEndToEndTest(unittest.TestCase):
    """走 Flask 接口，确认企业微信真的进了统一入口。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig = {"DB_PATH": config.DB_PATH, "MODE": config.MODE, "WECOM": dict(config.WECOM)}
        config.DB_PATH = os.path.join(self._tmp.name, "wecom.db")
        config.MODE = "mock"
        # 开发机上 .env 可能已经填了真实的 Token / AESKey，这里清掉，保证走的是 mock 分支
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


class WeComCryptoTest(unittest.TestCase):
    """官方加解密：造真密文，走真解密，别用假数据糊过去。"""

    AES_KEY = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQ"  # 43 位，符合 EncodingAESKey 长度
    CORP_ID = "wwtestcorp"

    def setUp(self):
        self.adapter = WeComAdapter()
        self._orig = {"MODE": config.MODE, "WECOM": dict(config.WECOM)}
        config.MODE = "real"
        config.WECOM = dict(
            config.WECOM,
            token="tok",
            corp_id=self.CORP_ID,
            encoding_aes_key=self.AES_KEY,
            webhook_url="",
        )

    def tearDown(self):
        config.MODE = self._orig["MODE"]
        config.WECOM = self._orig["WECOM"]

    def _sign(self, timestamp, nonce, content):
        raw = "".join(sorted(["tok", timestamp, nonce, content]))
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()

    def _xml(self, content="验收时间改到周四", msg_id="9001"):
        return (
            "<xml><ToUserName><![CDATA[wwtestcorp]]></ToUserName>"
            "<FromUserName><![CDATA[zhangsan]]></FromUserName>"
            "<CreateTime>1700000000</CreateTime>"
            "<MsgType><![CDATA[text]]></MsgType>"
            f"<Content><![CDATA[{content}]]></Content>"
            f"<MsgId>{msg_id}</MsgId>"
            "<AgentID>1000002</AgentID></xml>"
        )

    def _callback(self, xml_text):
        """按企业微信的方式拼一条回调：正文只有 <Encrypt>，签名三项挂 URL。"""
        encrypted = self.adapter.encrypt(xml_text)
        timestamp, nonce = "1700000000", "13579"
        return {
            "encrypt": encrypted,
            "msg_signature": self._sign(timestamp, nonce, encrypted),
            "timestamp": timestamp,
            "nonce": nonce,
        }

    def test_encrypt_decrypt_roundtrip(self):
        plain = self._xml()
        self.assertEqual(plain, self.adapter.decrypt(self.adapter.encrypt(plain)))

    def test_wrong_key_rejected(self):
        encrypted = self.adapter.encrypt(self._xml())
        config.WECOM = dict(config.WECOM, encoding_aes_key="Z" * 43)
        with self.assertRaises(ValueError):
            self.adapter.decrypt(encrypted)

    def test_receiveid_mismatch_rejected(self):
        encrypted = self.adapter.encrypt(self._xml(), receive_id="wwothercorp")
        with self.assertRaises(ValueError):
            self.adapter.decrypt(encrypted)

    def test_short_aes_key_rejected(self):
        config.WECOM = dict(config.WECOM, encoding_aes_key="tooshort")
        with self.assertRaises(ValueError):
            self.adapter.decrypt("anything")

    def test_parse_encrypted_xml(self):
        payload = self._callback(self._xml())
        self.assertTrue(self.adapter.verify(payload, {}))

        message = self.adapter.parse(payload)
        self.assertEqual("wecom", message["platform"])
        self.assertEqual("9001", message["event_id"])
        self.assertEqual("zhangsan", message["sender"]["id"])
        self.assertEqual("验收时间改到周四", message["content"]["text"])

    def test_event_callback_gets_stable_event_id(self):
        xml_text = (
            "<xml><ToUserName><![CDATA[wwtestcorp]]></ToUserName>"
            "<FromUserName><![CDATA[lisi]]></FromUserName>"
            "<CreateTime>1700000123</CreateTime>"
            "<MsgType><![CDATA[event]]></MsgType>"
            "<Event><![CDATA[enter_agent]]></Event></xml>"
        )
        first = self.adapter.parse(self._callback(xml_text))
        second = self.adapter.parse(self._callback(xml_text))
        self.assertEqual("text", first["msg_type"])
        self.assertIn("enter_agent", first["content"]["text"])
        # 事件没有 MsgId，靠「事件+时间+发送人」凑出的键必须稳定，否则重推会重复入库
        self.assertEqual(first["event_id"], second["event_id"])

    def test_echo_returns_decrypted_echostr(self):
        echostr = self.adapter.encrypt("1234567890123456")
        timestamp, nonce = "1700000000", "24680"
        query = {
            "echostr": echostr,
            "msg_signature": self._sign(timestamp, nonce, echostr),
            "timestamp": timestamp,
            "nonce": nonce,
        }
        self.assertEqual("1234567890123456", self.adapter.echo(query))

    def test_echo_rejects_bad_signature(self):
        echostr = self.adapter.encrypt("1234567890123456")
        query = {"echostr": echostr, "msg_signature": "bad", "timestamp": "1", "nonce": "2"}
        with self.assertRaises(ValueError):
            self.adapter.echo(query)


class WeComCallbackRouteTest(unittest.TestCase):
    """走 Flask 路由，确认 XML 正文 + URL 签名能真的入库。"""

    AES_KEY = WeComCryptoTest.AES_KEY

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig = {"DB_PATH": config.DB_PATH, "MODE": config.MODE, "WECOM": dict(config.WECOM)}
        config.DB_PATH = os.path.join(self._tmp.name, "wecom-callback.db")
        config.MODE = "real"
        config.WECOM = dict(
            config.WECOM,
            token="tok",
            corp_id="wwtestcorp",
            encoding_aes_key=self.AES_KEY,
            webhook_url="",
        )
        self.app = app_module.create_app()
        self.client = self.app.test_client()
        self.adapter = WeComAdapter()
        self.client.post("/api/login", json={
            "username": config.DEMO_USER,
            "password": config.DEMO_PASSWORD,
        })

    def tearDown(self):
        for key, value in self._orig.items():
            setattr(config, key, value)
        self._tmp.cleanup()

    def _signed_query(self, encrypted):
        timestamp, nonce = "1700000000", "112233"
        raw = "".join(sorted(["tok", timestamp, nonce, encrypted]))
        sig = hashlib.sha1(raw.encode("utf-8")).hexdigest()
        return f"?msg_signature={sig}&timestamp={timestamp}&nonce={nonce}"

    def test_post_encrypted_xml_creates_message(self):
        xml_text = (
            "<xml><ToUserName><![CDATA[wwtestcorp]]></ToUserName>"
            "<FromUserName><![CDATA[zhangsan]]></FromUserName>"
            "<CreateTime>1700000000</CreateTime>"
            "<MsgType><![CDATA[text]]></MsgType>"
            "<Content><![CDATA[加密回调也收到了]]></Content>"
            "<MsgId>777001</MsgId><AgentID>1000002</AgentID></xml>"
        )
        encrypted = self.adapter.encrypt(xml_text)
        body = f"<xml><ToUserName><![CDATA[wwtestcorp]]></ToUserName><Encrypt><![CDATA[{encrypted}]]></Encrypt><AgentID>1000002</AgentID></xml>"

        response = self.client.post(
            "/webhook/wecom" + self._signed_query(encrypted),
            data=body.encode("utf-8"),
            content_type="text/xml",
        )
        # 企业微信只认 200 + "success"，回 JSON 会被当成失败重推
        self.assertEqual(200, response.status_code)
        self.assertEqual("success", response.get_data(as_text=True))

        items = self.client.get("/api/messages?platform=wecom").get_json()["items"]
        self.assertTrue(any(item["content"].get("text") == "加密回调也收到了" for item in items))

    def test_post_rejects_tampered_signature(self):
        encrypted = self.adapter.encrypt("<xml><Content>hi</Content></xml>")
        body = f"<xml><Encrypt><![CDATA[{encrypted}]]></Encrypt></xml>"
        response = self.client.post(
            "/webhook/wecom?msg_signature=bad&timestamp=1&nonce=2",
            data=body.encode("utf-8"),
            content_type="text/xml",
        )
        self.assertEqual(400, response.status_code)

    def test_get_echo_returns_plaintext(self):
        echostr = self.adapter.encrypt("9876543210987654")
        # 真实回调里 echostr 是 URL 编码过的（Base64 带 + / =），这里照做
        query = urllib.parse.urlencode({
            "msg_signature": hashlib.sha1(
                "".join(sorted(["tok", "1700000000", "112233", echostr])).encode("utf-8")
            ).hexdigest(),
            "timestamp": "1700000000",
            "nonce": "112233",
            "echostr": echostr,
        })
        response = self.client.get("/webhook/wecom?" + query)
        self.assertEqual(200, response.status_code)
        self.assertEqual("9876543210987654", response.get_data(as_text=True))

    def test_get_not_allowed_for_feishu(self):
        self.assertEqual(405, self.client.get("/webhook/feishu").status_code)


if __name__ == "__main__":
    unittest.main()
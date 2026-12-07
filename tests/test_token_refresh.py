"""Token 失效后的即时刷新与重发（NFR-02 后半段）。

需求原文要求：收到 401/403 时立刻刷新 token，刷新期间的在途请求排队，
新 token 就绪后重发一次。这里测的就是「不把坏 token 带去下一轮退避重试」。

网络层不做真实请求：适配器的发送方法只依赖一个静态的 _post/_post_json，
在单测里替换掉它就能精确控制平台返回什么。
"""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
from adapters.dingtalk import DingTalkAdapter  # noqa: E402
from adapters.feishu import FeishuAdapter  # noqa: E402


class FeishuTokenRefreshTest(unittest.TestCase):
    def setUp(self):
        self._orig_mode = config.MODE
        self._orig_feishu = dict(config.FEISHU)
        config.MODE = "real"
        config.FEISHU.update({
            "app_id": "id-1",
            "app_secret": "secret-1",
            "webhook_url": "",
        })
        self.adapter = FeishuAdapter()
        self.token_calls = 0
        self.sent_auth_headers = []

    def tearDown(self):
        config.MODE = self._orig_mode
        config.FEISHU.clear()
        config.FEISHU.update(self._orig_feishu)

    def test_401_triggers_refresh_and_retry_once(self):
        def fake_post(url, body, headers=None):
            if "auth/v3" in url:
                self.token_calls += 1
                return {"code": 0, "tenant_access_token": f"t{self.token_calls}", "expire": 7200}
            self.sent_auth_headers.append(headers["Authorization"])
            if len(self.sent_auth_headers) == 1:
                return {"code": 401, "msg": "token invalid"}
            return {"code": 0, "data": {"message_id": "om-1"}}

        with mock.patch.object(FeishuAdapter, "_post", staticmethod(fake_post)):
            result = self.adapter.send("chat-1", "text", {"text": "在的"})

        self.assertTrue(result["ok"])
        self.assertEqual("om-1", result["platform_msg_id"])
        self.assertEqual(2, self.token_calls, "应当重新换一次 token，而不是复用缓存")
        self.assertEqual(
            ["Bearer t1", "Bearer t2"],
            self.sent_auth_headers,
            "重发必须用新 token",
        )

    def test_other_errors_do_not_retry(self):
        """业务错误（比如机器人被移出群）不是 token 问题，不该多打一次。"""
        sends = []

        def fake_post(url, body, headers=None):
            if "auth/v3" in url:
                return {"code": 0, "tenant_access_token": "t1", "expire": 7200}
            sends.append(url)
            return {"code": 230002, "msg": "bot is not in the chat"}

        with mock.patch.object(FeishuAdapter, "_post", staticmethod(fake_post)):
            result = self.adapter.send("chat-1", "text", {"text": "在的"})

        self.assertFalse(result["ok"])
        self.assertEqual(1, len(sends))


class DingTalkTokenRefreshTest(unittest.TestCase):
    def setUp(self):
        self._orig_mode = config.MODE
        self._orig_dingtalk = dict(config.DINGTALK)
        config.MODE = "real"
        config.DINGTALK.update({
            "app_key": "key-1",
            "app_secret": "secret-1",
            "webhook_url": "",
            "default_user_id": "",
        })

    def tearDown(self):
        config.MODE = self._orig_mode
        config.DINGTALK.clear()
        config.DINGTALK.update(self._orig_dingtalk)

    def test_old_api_token_invalid_retries_once(self):
        """旧版 oapi 用 errcode 表示 token 失效，40014 是「不合法的 access_token」。"""
        adapter = DingTalkAdapter()
        sends = []
        tokens = iter(["old-token", "new-token"])

        def fake_post_json(url, body, headers=None):
            if "asyncsend_v2" not in url:
                return {}
            sends.append(url)
            if len(sends) == 1:
                return {"errcode": 40014, "errmsg": "invalid access_token"}
            return {"errcode": 0, "task_id": 42}

        with mock.patch.object(DingTalkAdapter, "_post_json", staticmethod(fake_post_json)), \
                mock.patch.object(adapter, "_get_token", side_effect=lambda: next(tokens)):
            result = adapter.send("cid-1", "text", {"text": "在的"})

        self.assertTrue(result["ok"])
        self.assertEqual(2, len(sends))
        self.assertIn("access_token=new-token", sends[1])

    def test_robot_single_401_refreshes_app_token(self):
        """新版 api.dingtalk.com 的机器人单聊走 HTTP 401，同样要换 token 重发。"""
        config.DINGTALK["default_user_id"] = "user-1"
        adapter = DingTalkAdapter()
        token_calls = 0
        sends = []

        def fake_post_json(url, body, headers=None):
            nonlocal token_calls
            if "oauth2/accessToken" in url:
                token_calls += 1
                return {"accessToken": f"app-t{token_calls}", "expireIn": 7200}
            sends.append(headers["x-acs-dingtalk-access-token"])
            if len(sends) == 1:
                return {"errcode": 401, "errmsg": "unauthorized"}
            return {"processQueryKey": "pq-1"}

        with mock.patch.object(DingTalkAdapter, "_post_json", staticmethod(fake_post_json)):
            result = adapter.send("cid-1", "text", {"text": "在的"})

        self.assertTrue(result["ok"])
        self.assertEqual(["app-t1", "app-t2"], sends)


if __name__ == "__main__":
    unittest.main()
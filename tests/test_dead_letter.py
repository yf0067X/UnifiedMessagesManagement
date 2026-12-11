"""重试与死信路径的测试。

两个演示开关语义不同，容易混淆，这里各钉一条：
    - simulate_failure：前两次失败、第三次成功，用来展示「重试救回来」；
    - simulate_dead：每次都失败，把重试打满，用来展示 replying → send_failed → dead。

退避是真 sleep，测试里 mock 掉 time.sleep，别让用例等 7 秒。
"""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module  # noqa: E402
import config  # noqa: E402


class DeadLetterTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig = {"DB_PATH": config.DB_PATH, "MODE": config.MODE}
        config.DB_PATH = os.path.join(self._tmp.name, "dead.db")
        config.MODE = "mock"
        self.app = app_module.create_app()
        self.client = self.app.test_client()
        self.client.post("/api/login", json={
            "username": config.DEMO_USER,
            "password": config.DEMO_PASSWORD,
        })
        self._sleep_patcher = mock.patch("core.service.time.sleep")
        self.sleep = self._sleep_patcher.start()

    def tearDown(self):
        self._sleep_patcher.stop()
        for key, value in self._orig.items():
            setattr(config, key, value)
        self._tmp.cleanup()

    def _ready_message(self) -> str:
        """造一条消息并推进到 processed，回复前的状态。"""
        mid = self.client.post("/api/mock/push", json={"platform": "feishu"}).get_json()["message_id"]
        self.client.post(f"/api/messages/{mid}/display")
        self.client.post(f"/api/messages/{mid}/process")
        return mid

    def _traces(self, mid: str) -> list:
        return [t["status"] for t in self.client.get(f"/api/messages/{mid}").get_json()["traces"]]

    def test_simulate_failure_recovers_after_retry(self):
        mid = self._ready_message()
        body = self.client.post(f"/api/messages/{mid}/reply",
                                json={"text": "重试后成功", "simulate_failure": True}).get_json()

        self.assertIs(True, body["ok"])
        self.assertEqual("replied", body["result"])
        self.assertEqual(2, self._traces(mid).count("send_retry"))
        # 只统计重试退避等待（0.5s、1.0s）；适配器 mock 模式还有一段固定演示 pacing（0.25s），
        # 那是模拟网络耗时，不属于重试退避，不计入次数。
        backoff_sleeps = [c.args[0] for c in self.sleep.call_args_list
                          if c.args[0] >= config.RETRY_BASE_DELAY]
        self.assertEqual(2, len(backoff_sleeps))

    def test_simulate_dead_exhausts_retries_into_dead(self):
        mid = self._ready_message()
        body = self.client.post(f"/api/messages/{mid}/reply",
                                json={"text": "注定失败", "simulate_dead": True}).get_json()

        self.assertIs(False, body["ok"])
        self.assertEqual("dead", body["result"])
        self.assertEqual("dead", body["message"]["status"])
        self.assertTrue(body["error"])

        traces = self._traces(mid)
        self.assertIn("send_failed", traces)
        self.assertEqual("dead", traces[-1])
        # 最后一次失败不再等，所以退避次数是 4 而不是 5
        self.assertEqual(config.RETRY_MAX_TIMES - 1, self.sleep.call_count)

    def test_dead_message_cannot_be_replied_again(self):
        mid = self._ready_message()
        self.client.post(f"/api/messages/{mid}/reply", json={"text": "注定失败", "simulate_dead": True})

        resp = self.client.post(f"/api/messages/{mid}/reply", json={"text": "再试一次"})
        self.assertEqual(409, resp.status_code)


if __name__ == "__main__":
    unittest.main()
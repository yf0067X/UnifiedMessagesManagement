"""企业微信适配器。

发送方向按这个顺序判断：
    1. WECOM_WEBHOOK_URL 有值 → 群机器人 Webhook，不需要 corp_id / secret
    2. UMM_MODE=mock          → 假装发成功，用来演示闭环
    3. UMM_MODE=real          → 自建应用消息（corp_id + corp_secret 换 access_token）

接收方向说明（这点必须讲清楚，别让人以为全通了）：
企业微信官方回调是「GET 验证 + XML + AES 加密」，解密要用 EncodingAESKey 做
AES-CBC，本仓库没引密码库，所以这条**还没实现**。现在能收的是：
    - 模拟模式：mock_feed 造的标准事件；
    - 真实模式：第三方转发/自建中转推过来的明文 JSON。
收到的加密回调会明确报错进解析失败队列，不会假装成功。
验签能做的部分已经做了：msg_signature = sha1(sort(token, timestamp, nonce, encrypt))，
和官方文档一致，常量时间比较。
"""

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request

import config
from adapters.base import PlatformAdapter
from core.schema import make_message


def _header(headers, name: str, default: str = "") -> str:
    """大小写不敏感地取 header。Flask 的 EnvironHeaders 和普通 dict 都要能取。"""
    if headers is None:
        return default
    for key, value in dict(headers).items():
        if str(key).lower() == name.lower():
            return str(value)
    return default


class WeComAdapter(PlatformAdapter):
    name = "wecom"
    display_name = "企业微信"

    def __init__(self) -> None:
        self._token = ""
        self._token_expire_at = 0.0

    # ------------------------------------------------------------ 验签
    def verify(self, payload: dict, headers: dict) -> bool:
        if config.MODE == "mock":
            return True

        token = config.WECOM.get("token", "")
        # 真实模式没配 Token 就等于回调口全开，一律拒绝（和飞书/钉钉一个口径）
        if not token:
            return False

        signature = (
            _header(headers, "x-wecom-signature")
            or payload.get("msg_signature", "")
            or payload.get("signature", "")
        )
        timestamp = (
            _header(headers, "x-wecom-timestamp")
            or payload.get("timestamp", "")
        )
        nonce = (
            _header(headers, "x-wecom-nonce")
            or payload.get("nonce", "")
        )
        # URL 验证带 echostr，业务回调带 encrypt，两者算法一样，谁有就算谁
        content = payload.get("echostr") or payload.get("encrypt", "")
        if not (signature and timestamp and nonce and content):
            return False

        raw = "".join(sorted([str(token), str(timestamp), str(nonce), str(content)]))
        expected = hashlib.sha1(raw.encode("utf-8")).hexdigest()
        return hmac.compare_digest(expected, signature)

    # ------------------------------------------------------------ 解析
    def parse(self, payload: dict) -> dict:
        """解析明文 JSON 事件。

        企业微信官方回调是加密 XML，这里收到 encrypt 字段就直接报错，
        让这条消息进解析失败队列等人工处理，而不是编一条假消息出来。
        """
        if payload.get("encrypt"):
            raise ValueError("企业微信加密回调尚未支持（需要 EncodingAESKey 做 AES 解密）")

        # 兼容两种写法：{msgid, from:{userid,name}, chatid, msgtype, text:{content}}
        # 以及第三方中转常用的扁平写法 {msg_id, sender_id, sender_name, chat_id, content}
        sender = payload.get("from") or {}
        sender_id = sender.get("userid") or payload.get("sender_id") or "unknown"
        sender_name = sender.get("name") or payload.get("sender_name") or "企业微信用户"

        conversation_id = payload.get("chatid") or payload.get("chat_id") or sender_id
        conversation_name = payload.get("chatname") or payload.get("chat_name") or conversation_id

        msg_type = payload.get("msgtype") or payload.get("msg_type") or "text"
        body = payload.get("text") or {}

        if msg_type == "text":
            text = body.get("content") or payload.get("content") or ""
            content = {"text": text}
        elif msg_type in ("file", "image"):
            content = {
                "file_name": body.get("file_name") or payload.get("file_name") or "未命名文件",
                "file_key": body.get("media_id") or payload.get("media_id", ""),
            }
            msg_type = "file"
        else:
            # 语音、视频、图文这类暂不支持的类型，落成文件占位，至少不漏消息
            content = {"file_name": f"{msg_type} 消息（暂不支持预览）"}
            msg_type = "file"

        return make_message(
            platform=self.name,
            event_id=payload.get("msgid") or payload.get("msg_id") or "",
            conversation={"id": conversation_id, "name": conversation_name},
            sender={"id": sender_id, "name": sender_name},
            msg_type=msg_type,
            content=content,
        )

    # ------------------------------------------------------------ 发送
    def send(self, conversation_id: str, msg_type: str, content: dict) -> dict:
        webhook = config.WECOM.get("webhook_url", "")
        if webhook:
            # 群机器人 Webhook 不需要 corp_id / secret，mock 模式下也照发，
            # 演示时消息真的会进企业微信群。
            return self._send_by_webhook(webhook, msg_type, content)

        if config.MODE == "mock":
            time.sleep(0.2)
            return {"ok": True, "platform_msg_id": f"wm_mock_{int(time.time() * 1000)}", "error": ""}

        if msg_type != "text":
            return {
                "ok": False,
                "platform_msg_id": "",
                "error": "企业微信应用消息发文件要先上传临时素材拿 media_id，当前只支持文本",
            }

        token = self._get_token()
        if not token:
            return {"ok": False, "platform_msg_id": "", "error": "获取企业微信 access_token 失败"}

        # conversation_id 在真实模式下按 userid 用（企业微信应用消息是发给人的，不是发给会话的）
        touser = config.WECOM.get("default_user_id") or conversation_id
        body = {
            "touser": touser,
            "msgtype": "text",
            "agentid": config.WECOM.get("agent_id", ""),
            "text": {"content": content.get("text", "")},
        }
        result = self._post_json(
            f"{config.WECOM['base_url']}/message/send?access_token={urllib.parse.quote(token)}",
            body,
        )
        if result.get("errcode") == 0:
            return {"ok": True, "platform_msg_id": str(result.get("msgid", "")), "error": ""}
        return {"ok": False, "platform_msg_id": "", "error": result.get("errmsg", "企业微信返回未知错误")}

    def _send_by_webhook(self, url: str, msg_type: str, content: dict) -> dict:
        if msg_type != "text":
            return {
                "ok": False,
                "platform_msg_id": "",
                "error": "群机器人 Webhook 只能发文本；发文件要走应用消息 + 临时素材",
            }

        payload = {"msgtype": "text", "text": {"content": content.get("text", "")}}
        result = self._post_json(url, payload)
        if result.get("errcode") == 0:
            return {"ok": True, "platform_msg_id": "", "error": ""}
        return {"ok": False, "platform_msg_id": "", "error": result.get("errmsg") or f"Webhook 返回 {result}"}

    def _get_token(self) -> str:
        """缓存 access_token，剩余有效期不足阈值时提前刷新。"""
        if self._token and time.time() < self._token_expire_at - config.TOKEN_REFRESH_THRESHOLD:
            return self._token

        query = urllib.parse.urlencode({
            "corpid": config.WECOM.get("corp_id", ""),
            "corpsecret": config.WECOM.get("corp_secret", ""),
        })
        try:
            with urllib.request.urlopen(f"{config.WECOM['base_url']}/gettoken?{query}", timeout=10) as resp:
                result = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, json.JSONDecodeError):
            return ""

        if result.get("errcode") == 0:
            self._token = result.get("access_token", "")
            self._token_expire_at = time.time() + int(result.get("expires_in", 7200))
            return self._token
        return ""

    @staticmethod
    def _post_json(url: str, body: dict) -> dict:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url, data=data,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return {"errcode": e.code, "errmsg": f"HTTP {e.code}"}
        except urllib.error.URLError as e:
            return {"errcode": -1, "errmsg": f"网络错误: {e.reason}"}
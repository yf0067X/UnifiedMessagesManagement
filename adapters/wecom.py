"""企业微信适配器。

发送方向按这个顺序判断：
    1. WECOM_WEBHOOK_URL 有值 → 群机器人 Webhook，不需要 corp_id / secret
    2. UMM_MODE=mock          → 假装发成功，用来演示闭环
    3. UMM_MODE=real          → 自建应用消息（corp_id + corp_secret 换 access_token）

接收方向支持两种：
    - 官方回调（XML + AES）：WECOM_TOKEN + WECOM_ENCODING_AES_KEY 配齐后能解，
      连保存回调地址时那个 echostr 校验也走同一套解密；
    - 明文 JSON：第三方中转或自建中转发过来的扁平写法，直接按字段解析。

企业微信官方加解密规则（与「加解密方案说明」一致）：
    AESKey  = base64_decode(EncodingAESKey + "=")      # 43 位补一个 = 得到 32 字节
    IV      = AESKey[:16]
    明文     = PKCS#7 填充( 随机 16 字节 + 4 字节网络序消息长度 + 消息 + receiveid )
    receiveid 自建应用填 CorpID
验签规则：msg_signature = sha1(sort(token, timestamp, nonce, encrypt))，常量时间比较。
"""

import base64
import hashlib
import hmac
import json
import os
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import config
from adapters.base import PlatformAdapter
from core.schema import make_message

# 企业微信 XML 回调里的大小写字段 → 内部统一的小写下划线写法。
# 官方文档里字段首字母大写（ToUserName / FromUserName / Encrypt…），
# 和 JSON 明文那套字段名对不上，这里一次性拉平，后面只认一套。
_XML_FIELDS = {
    "tousername": "to_user",
    "fromusername": "from_user",
    "createtime": "create_time",
    "msgtype": "msg_type",
    "msgid": "msg_id",
    "agentid": "agent_id",
    "chatid": "chat_id",
    "content": "content",
    "mediaid": "media_id",
    "filename": "file_name",
    "picurl": "pic_url",
    "event": "event",
    "eventkey": "event_key",
    "encrypt": "encrypt",
}


def _header(headers, name: str, default: str = "") -> str:
    """大小写不敏感地取 header。Flask 的 EnvironHeaders 和普通 dict 都要能取。"""
    if headers is None:
        return default
    for key, value in dict(headers).items():
        if str(key).lower() == name.lower():
            return str(value)
    return default


def parse_xml(text: str) -> dict:
    """把企业微信的 XML 回调拍平成 dict。

    只认白名单字段，拍平后键名统一成小写下划线；不认识的字段丢掉，
    免得把一堆没用的 XML 原样塞进消息体。
    """
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise ValueError(f"企业微信回调不是合法 XML：{e}") from e

    data: dict[str, str] = {}
    for node in root:
        key = str(node.tag).lower()
        data[_XML_FIELDS.get(key, key)] = (node.text or "").strip()
    return data


class WeComAdapter(PlatformAdapter):
    name = "wecom"
    display_name = "企业微信"

    def __init__(self) -> None:
        self._token = ""
        self._token_expire_at = 0.0

    # ------------------------------------------------------------ 加解密
    @staticmethod
    def _aes_key() -> bytes:
        """EncodingAESKey 是 43 位 Base64（少了结尾的 =），补上再解出 32 字节。"""
        key = (config.WECOM.get("encoding_aes_key") or "").strip()
        if len(key) != 43:
            raise ValueError("WECOM_ENCODING_AES_KEY 必须是 43 位，去企业微信后台复制完整值")
        return base64.b64decode(key + "=", validate=True)

    @staticmethod
    def _cipher(key: bytes):
        """按需导入密码库：没装 cryptography 时只有解密这条路走不通，其他功能照旧。"""
        try:
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        except ImportError as e:  # pragma: no cover - 环境问题，不在单测覆盖范围
            raise ValueError("缺少 cryptography，请先 pip install cryptography") from e
        return Cipher(algorithms.AES(key), modes.CBC(key[:16]))

    def decrypt(self, encrypted: str) -> str:
        """解一条加密回调（或 echostr），返回 XML/明文文本。"""
        key = self._aes_key()
        try:
            raw = base64.b64decode(encrypted, validate=True)
        except Exception as e:
            raise ValueError(f"密文不是合法 Base64：{e}") from e

        cipher = self._cipher(key)
        decryptor = cipher.decryptor()
        padded = decryptor.update(raw) + decryptor.finalize()

        # PKCS#7：企业微信用 32 字节块，最后一个字节就是填充长度
        pad = padded[-1] if padded else 0
        if pad < 1 or pad > 32 or padded[-pad:] != bytes([pad]) * pad:
            raise ValueError("解密失败：PKCS#7 填充不合法，多半是 EncodingAESKey 填错了")
        plain = padded[:-pad]

        if len(plain) < 20:
            raise ValueError("解密失败：明文长度不足")
        msg_len = struct.unpack("!I", plain[16:20])[0]
        message = plain[20:20 + msg_len].decode("utf-8", "replace")
        receive_id = plain[20 + msg_len:].decode("utf-8", "replace")

        # 配了 CorpID 就核对，防止别家企业的回调被转发进来
        corp_id = config.WECOM.get("corp_id", "")
        if corp_id and receive_id != corp_id:
            raise ValueError(f"解密失败：receiveid={receive_id} 与配置的 CorpID 不一致")
        return message

    def encrypt(self, text: str, receive_id: str = "") -> str:
        """加密一段明文。回 echostr 用不到它，但自测和单测要能造出真实密文。"""
        key = self._aes_key()
        body = text.encode("utf-8")
        payload = (
            os.urandom(16)
            + struct.pack("!I", len(body))
            + body
            + (receive_id or config.WECOM.get("corp_id", "")).encode("utf-8")
        )
        pad = 32 - len(payload) % 32
        payload += bytes([pad]) * pad

        cipher = self._cipher(key)
        encryptor = cipher.encryptor()
        return base64.b64encode(encryptor.update(payload) + encryptor.finalize()).decode("ascii")

    def echo(self, query: dict) -> str:
        """处理「保存回调地址」时企业微信发来的 GET 校验，返回解密后的 echostr。"""
        if not self.verify(query, {}):
            raise ValueError("签名校验未通过")
        echostr = str(query.get("echostr", ""))
        if not echostr:
            raise ValueError("缺少 echostr")
        # 没配 EncodingAESKey 时说明用的是明文模式，原样返回即可
        if not config.WECOM.get("encoding_aes_key"):
            return echostr
        return self.decrypt(echostr)

    # ------------------------------------------------------------ 验签
    def verify(self, payload: dict, headers: dict) -> bool:
        token = config.WECOM.get("token", "")
        # 没配 Token 就无从验签：mock 模式下放行（本地演示要能灌数据），real 模式一律拒绝。
        # 配了 Token 就必须真算签名——哪怕跑的是 mock 模式，企微回调也该照官方规则校验，
        # 否则公网口子一开，任何人都能伪造消息入库。
        if not token:
            return config.MODE == "mock"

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
        """解析企业微信回调：官方加密 XML 先解密再拍平，明文 JSON 直接用。

        解密失败一律抛 ValueError，让这条消息进解析失败队列等人工处理，
        绝不编一条假消息出来冒充收成功。
        """
        encrypted = payload.get("encrypt") or payload.get("Encrypt")
        if encrypted:
            payload = parse_xml(self.decrypt(str(encrypted)))

        # 兼容两种写法：{msgid, from:{userid,name}, chatid, msgtype, text:{content}}
        # 以及第三方中转常用的扁平写法 {msg_id, sender_id, sender_name, chat_id, content}
        sender = payload.get("from") or {}
        sender_id = (
            sender.get("userid")
            or payload.get("sender_id")
            or payload.get("from_user")
            or "unknown"
        )
        sender_name = (
            sender.get("name")
            or payload.get("sender_name")
            or payload.get("from_user")
            or "企业微信用户"
        )

        conversation_id = payload.get("chatid") or payload.get("chat_id") or sender_id
        conversation_name = payload.get("chatname") or payload.get("chat_name") or conversation_id

        # 企微应用回调单聊时会话 ID 就是发信人 userid；带独立 ChatId 的是群聊。
        chat_type = "group" if conversation_id and conversation_id != sender_id else "direct"

        msg_type = (payload.get("msgtype") or payload.get("msg_type") or "text").lower()
        body = payload.get("text") or {}
        if not isinstance(body, dict):
            body = {}

        # 官方 XML 里没有 MsgId 的事件（进入应用、菜单点击）用「事件+时间+发送人」凑幂等键，
        # 否则同一秒里同一人连点两次会被判成重复
        event_id = payload.get("msgid") or payload.get("msg_id") or ""
        if not event_id and encrypted:
            event_id = "evt-{}-{}-{}".format(
                payload.get("event") or msg_type,
                payload.get("create_time") or int(time.time()),
                sender_id,
            )

        if msg_type == "text":
            content = {"text": body.get("content") or payload.get("content") or ""}
        elif msg_type in ("file", "image"):
            content = {
                "file_name": body.get("file_name") or payload.get("file_name") or "未命名文件",
                "file_key": body.get("media_id") or payload.get("media_id", ""),
            }
            msg_type = "file"
        elif msg_type == "event":
            # 事件类回调也落成一条文本消息，至少不漏消息，人工能看见发生了什么
            content = {"text": f"事件通知：{payload.get('event') or 'unknown'}"}
            msg_type = "text"
        else:
            # 语音、视频、图文这类暂不支持的类型，落成文件占位，至少不漏消息
            content = {"file_name": f"{msg_type} 消息（暂不支持预览）"}
            msg_type = "file"

        # 原路返回用的凭证：应用回调里 FromUserName 就是发消息的人的 userid，
        # 配上应用 Secret 就能按人回应用消息，消息落回他和应用的会话，而不是群里。
        reply_context = {}
        if payload.get("from_user") or encrypted:
            reply_context = {"from_user": sender_id, "chat_id": conversation_id}

        return make_message(
            platform=self.name,
            event_id=event_id,
            conversation={"id": conversation_id, "name": conversation_name,
                          "chat_type": chat_type},
            sender={"id": sender_id, "name": sender_name},
            msg_type=msg_type,
            content=content,
            reply_context=reply_context,
        )

    # ------------------------------------------------------------ 发送
    def send(self, conversation_id: str, msg_type: str, content: dict,
             context: dict | None = None) -> dict:
        # 通道零：原路返回。消息是从应用回调进来的（带 FromUserName），
        # 且配了应用 Secret 和 AgentId，就按人回一条应用消息，落回原会话。
        # 这是「群里问、群里答」之外唯一能对准发信人的通道；群机器人只会
        # 把回复灌进它挂的那个群，谁问的都混在一起。
        from_user = (context or {}).get("from_user", "")
        # 收件人优先用凭证里的发信人；老消息没存 from_user 时，应用回调的
        # conversation_id 本身就是 userid，按它发同样落在对方会话里。
        # 不加这个兜底，老消息的回复会跳过应用通道、掉进群机器人 Webhook，
        # 结果是「私聊问的问题被答到群里」——比发失败更难被发现。
        receiver = from_user or conversation_id

        app_error = ""
        if (receiver and msg_type == "text"
                and config.WECOM.get("corp_secret") and config.WECOM.get("agent_id")
                and config.MODE == "real"):
            # 只在真实模式下走按人发送：模拟消息里的 userid 是编的，
            # 拿去打真实接口除了白等一轮超时没有任何意义。
            result = self._send_app_text(receiver, content.get("text", ""))
            if result.get("ok"):
                return result
            app_error = result.get("error", "")

        webhook = config.WECOM.get("webhook_url", "")
        if webhook and not app_error:
            # 群机器人 Webhook 不需要 corp_id / secret，mock 模式下也照发，
            # 演示时消息真的会进企业微信群。
            return self._send_by_webhook(webhook, msg_type, content)

        if app_error:
            # 按人发过了、确实发不出去，就别再往群里兜底：
            # 把私聊的回复灌进群，用户以为回给了对方，实际全场都看见。
            return {"ok": False, "platform_msg_id": "", "error": app_error}

        if config.MODE == "mock":
            time.sleep(0.2)
            return {"ok": True, "platform_msg_id": f"wm_mock_{int(time.time() * 1000)}",
                    "error": "", "channel": "mock"}

        if msg_type != "text":
            return {
                "ok": False,
                "platform_msg_id": "",
                "error": "企业微信应用消息发文件要先上传临时素材拿 media_id，当前只支持文本",
            }

        # conversation_id 在真实模式下按 userid 用（企业微信应用消息是发给人的，不是发给会话的）
        touser = config.WECOM.get("default_user_id") or conversation_id
        return self._send_app_text(touser, content.get("text", ""))

    def _send_app_text(self, user_id: str, text: str) -> dict:
        """以自建应用身份给某个人发一条文本，落在他和应用的消息会话里。"""
        token = self._get_token()
        if not token:
            return {"ok": False, "platform_msg_id": "", "error": "获取企业微信 access_token 失败"}

        body = {
            "touser": user_id,
            "msgtype": "text",
            "agentid": config.WECOM.get("agent_id", ""),
            "text": {"content": text},
        }
        result = self._post_json(
            f"{config.WECOM['base_url']}/message/send?access_token={urllib.parse.quote(token)}",
            body,
        )
        if result.get("errcode") == 0:
            return {"ok": True, "platform_msg_id": str(result.get("msgid", "")),
                    "error": "", "channel": "app"}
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
            return {"ok": True, "platform_msg_id": "", "error": "", "channel": "webhook"}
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
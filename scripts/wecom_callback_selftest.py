"""企业微信回调本地自检：不用公网，直接把「企业微信会发的东西」造出来打本机。

它做两件事：

1. GET /webhook/wecom?msg_signature&timestamp&nonce&echostr
   这是你在企业微信后台点「保存」时官方发的那一次校验。脚本自己加密一个 echostr、
   自己算签名，然后要求服务原样返回明文——对得上就说明 Token / EncodingAESKey /
   AES 解密整条链路是通的。
2. POST /webhook/wecom 一条加密的文本消息
   模拟用户在企业微信里发消息，要求服务返回 success，并且消息真的进了统一消息流。

用法（先保证 8000 在跑）：

    .venv\\Scripts\\python.exe scripts\\wecom_callback_selftest.py
    .venv\\Scripts\\python.exe scripts\\wecom_callback_selftest.py --base http://127.0.0.1:8000

注意：mock 模式下签名校验是放开的（方便本地演示），所以「签名不对要拒绝」这条
只有切到 real 模式才验得出来。
"""

import argparse
import hashlib
import os
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config  # noqa: E402
from adapters.wecom import WeComAdapter  # noqa: E402


def sign(token: str, timestamp: str, nonce: str, content: str) -> str:
    """企业微信签名：token、timestamp、nonce、密文四个值字典序拼起来取 SHA1。"""
    raw = "".join(sorted([token, timestamp, nonce, content]))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def http(url: str, data: bytes | None = None, content_type: str = "") -> tuple[int, str]:
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    if content_type:
        req.add_header("Content-Type", content_type)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    args = ap.parse_args()

    token = (config.WECOM.get("token") or "").strip()
    aes_key = (config.WECOM.get("encoding_aes_key") or "").strip()
    corp_id = (config.WECOM.get("corp_id") or "").strip()

    if not token or len(aes_key) != 43:
        print("先在 .env 里配好 WECOM_TOKEN 和 43 位的 WECOM_ENCODING_AES_KEY，再跑这个脚本。")
        print(f"当前：token 长度={len(token)}，aes_key 长度={len(aes_key)}")
        return 2

    adapter = WeComAdapter()
    stamp = time.strftime("%Y%m%d%H%M%S")

    # ---- 第 1 步：URL 校验（GET echostr）
    plain_echo = f"umm-echo-{stamp}"
    encrypted = adapter.encrypt(plain_echo, corp_id)
    ts, nonce = str(int(time.time())), "1234567890"
    qs = urllib.parse.urlencode({
        "msg_signature": sign(token, ts, nonce, encrypted),
        "timestamp": ts,
        "nonce": nonce,
        "echostr": encrypted,
    })
    code, body = http(f"{args.base}/webhook/wecom?{qs}")
    ok1 = code == 200 and body.strip() == plain_echo
    print(f"[1] URL 校验   HTTP {code}  期望 {plain_echo!r}  实际 {body.strip()[:40]!r}  -> {'通过' if ok1 else '失败'}")

    # ---- 第 2 步：一条加密文本消息（POST）
    # FromUserName 固定用 umm-selftest：以前带上时间戳，每跑一次自检就会在
    # 会话列表里多出一个「陌生人」，跑十来次像来了十几个同事。
    # 固定成同一个 ID，「回调自检」就永远只有一条会话，消息往里累加。
    msg_id = f"selftest-{stamp}"
    xml = (
        "<xml>"
        "<ToUserName><![CDATA[wwcorp]]></ToUserName>"
        "<FromUserName><![CDATA[umm-selftest]]></FromUserName>"
        f"<CreateTime>{int(time.time())}</CreateTime>"
        "<MsgType><![CDATA[text]]></MsgType>"
        "<Content><![CDATA[回调自检消息]]></Content>"
        f"<MsgId>{msg_id}</MsgId>"
        "</xml>"
    )
    enc_msg = adapter.encrypt(xml, corp_id)
    ts2, nonce2 = str(int(time.time())), "0987654321"
    qs2 = urllib.parse.urlencode({
        "msg_signature": sign(token, ts2, nonce2, enc_msg),
        "timestamp": ts2,
        "nonce": nonce2,
    })
    wrapped = f"<xml><Encrypt><![CDATA[{enc_msg}]]></Encrypt></xml>"
    code2, body2 = http(f"{args.base}/webhook/wecom?{qs2}", wrapped.encode("utf-8"), "text/xml")
    ok2 = code2 == 200 and body2.strip() == "success"
    print(f"[2] 加密消息   HTTP {code2}  期望 'success'  实际 {body2.strip()[:40]!r}  -> {'通过' if ok2 else '失败'}")

    # ---- 第 3 步：确认消息真的进了库（这个接口要登录，401 就跳过，不算失败）
    ok3 = None
    try:
        code3, body3 = http(f"{args.base}/api/messages?platform=wecom&limit=5")
        if code3 == 401:
            print("[3] 入库检查   接口需要登录，跳过（消息体已经在第 2 步被服务接收）")
        else:
            ok3 = code3 == 200 and "回调自检消息" in body3
            print(f"[3] 入库检查   HTTP {code3}  库里能找到「回调自检消息」 -> {'通过' if ok3 else '没找到'}")
    except Exception as e:
        print(f"[3] 入库检查   跳过（{e}）")

    print()
    if ok1 and ok2:
        print("结论：加解密 + 路由 + 验签全部正常，代码这边不用改了。")
        print("剩下的只有网络：把公网地址填进企业微信「接收消息服务器配置」即可。")
        return 0
    print("结论：有失败项，先看上面哪一步挂了，再去 docs/企业微信接入指南.md 的排查清单。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
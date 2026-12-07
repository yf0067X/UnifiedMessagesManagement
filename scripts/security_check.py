"""安全面自检：不打第三方，只打本机实例，检查鉴权、注入、信息泄露。

用法：python scripts/security_check.py --base http://127.0.0.1:8023
不修改数据，全部是只读或注定被拒的请求。
"""
import argparse
import http.cookiejar
import json
import urllib.error
import urllib.parse
import urllib.request

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  -> {detail}" if not ok else ""))


class Client:
    def __init__(self, base):
        self.base = base
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def raw(self, method, path, body=None, opener=None):
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        op = opener or self.opener
        try:
            with op.open(req, timeout=10) as r:
                text = r.read().decode("utf-8", "replace")
                return r.status, text, dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace"), dict(e.headers)

    def api(self, method, path, body=None):
        status, text, _ = self.raw(method, path, body)
        try:
            return status, json.loads(text)
        except Exception:
            return status, {"_raw": text[:200]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    args = ap.parse_args()
    c = Client(args.base)

    print("== 1. 未登录一律拒绝 ==")
    anon = Client(args.base)
    for method, path in [
        ("GET", "/api/overview"),
        ("GET", "/api/messages"),
        ("GET", "/api/messages/anything"),
        ("GET", "/api/todos"),
        ("POST", "/api/reset"),
        ("POST", "/api/mock/push"),
        ("POST", "/api/mock/seed"),
        ("GET", "/api/stream"),
    ]:
        status, _ = anon.api(method, path, {} if method == "POST" else None)
        check(f"未登录 {method} {path} 返回 401", status == 401, f"实际 {status}")

    print("\n== 2. 登录与会话 ==")
    status, body = c.api("POST", "/api/login", {"username": "demo", "password": "wrong-password"})
    check("错误密码被拒", status in (401, 403), f"实际 {status}")
    status, body = anon.api("POST", "/api/login", {"username": "demo", "password": ""})
    check("空密码被拒", status in (400, 401, 403), f"实际 {status}")

    status, body = c.api("POST", "/api/login", {"username": "demo", "password": "demo1234"})
    check("正确密码可登录", status == 200, f"实际 {status}")
    cookies = list(c.jar)
    names = {ck.name: ck for ck in cookies}
    for ck in cookies:
        print(f"     cookie {ck.name}: httponly={'HttpOnly' in str(ck._rest) or ck.has_nonstandard_attr('HttpOnly')}")
    check("会话 cookie 存在", bool(cookies), f"{len(cookies)} 个")
    if cookies:
        has_httponly = any(ck.has_nonstandard_attr("HttpOnly") for ck in cookies)
        check("会话 cookie 带 HttpOnly（JS 读不到）", has_httponly, "没带，XSS 可直接偷会话")

    print("\n== 3. 回调入口 ==")
    status, body = anon.api("POST", "/webhook/wecom", {"msgid": "forge-1", "content": "伪造"})
    check("未签名企业微信回调被拒（403/400）", status in (400, 403), f"实际 {status}")
    status, body = anon.api("POST", "/webhook/feishu", {"msgid": "forge-2"})
    check("未签名飞书回调被拒（403/400）", status in (400, 403), f"实际 {status}")
    status, body = anon.api("POST", "/webhook/nosuch", {"msgid": "x"})
    check("未知平台回调被拒（403/404）", status in (403, 404), f"实际 {status}")
    status, body = anon.api("GET", "/webhook/nosuch")
    check("未知平台 GET 404", status == 404, f"实际 {status}")
    status, body = anon.api("GET", "/webhook/wecom?echostr=x&msg_signature=bad&timestamp=1&nonce=2")
    check("伪造 echostr 校验被拒", status in (400, 403), f"实际 {status}")

    print("\n== 4. 注入与越权 ==")
    payloads = [
        "/api/messages?platform=wecom'%20OR%201=1--",
        "/api/messages?platform=wecom%22%20OR%20%221%22=%221",
        "/api/messages?state=stored'%3B%20DROP%20TABLE%20messages%3B--",
    ]
    for p in payloads:
        status, body = c.api("GET", p)
        check(f"注入串不报 500：{p[:38]}…", status == 200, f"实际 {status}")
    status, body = c.api("GET", "/api/messages")
    check("注入尝试后消息表仍在（接口还能正常返回）", status == 200 and "items" in body, str(body)[:120])
    status, body = c.api("GET", "/api/messages/does-not-exist")
    check("不存在的消息 404", status == 404, f"实际 {status}")
    status, body = c.api("POST", "/api/todos/does-not-exist/done", {})
    check("不存在的待办不炸（幂等或 404）", status in (200, 404), f"实际 {status}")

    print("\n== 5. 信息泄露 ==")
    status, text, headers = anon.raw("GET", "/healthz")
    leak = [w for w in ("token", "secret", "aes", "key=", "password") if w in text.lower()]
    check("/healthz 不暴露凭证字段", not leak, f"发现 {leak}")
    check("/healthz 不需要登录即可探活（给监控用）", status == 200, f"实际 {status}")
    status, text, headers = anon.raw("GET", "/api/overview")
    check("未登录时错误响应不带内部堆栈", "Traceback" not in text and "site-packages" not in text, text[:120])
    server = headers.get("Server", "")
    print(f"     Server 头：{server}")

    print("\n== 6. 破坏性接口必须登录 ==")
    status, _ = anon.api("POST", "/api/reset")
    check("未登录不能清库", status == 401, f"实际 {status}")

    total = len(RESULTS)
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print("\n" + "=" * 56)
    print(f"共 {total} 项安全检查，通过 {passed} 项，失败 {total - passed} 项")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"  FAIL  {name}  ->  {detail}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
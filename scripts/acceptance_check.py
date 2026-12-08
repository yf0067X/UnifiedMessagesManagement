"""端到端功能验收脚本。

和 tests/ 里的单测不同，这个脚本**打真实的 HTTP 接口**：起一个服务，用
cookie 会话走完「登录 → 收消息 → 推状态 → 回复 → 确认 → 待办 → 清库」的
全链路，逐条比对预期，最后打印通过/失败清单。

用法（先起服务，再跑它）：

    # 建议用一个独立的临时库，随便怎么造数据都不影响演示库；
    # 把企微回调凭证清空，让「未签名回调」这条走确定性的分支
    UMM_PORT=8020 UMM_DB_PATH=/tmp/accept.db UMM_MODE=mock \
        WECOM_TOKEN= WECOM_ENCODING_AES_KEY= \
        python app.py &

    python scripts/acceptance_check.py --base http://127.0.0.1:8020

退出码：0 表示全部通过，1 表示有失败项（便于挂到 CI 上）。
"""

import argparse
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from http.cookiejar import CookieJar

RESULTS = []


def check(name, ok, detail=""):
    """记一条检查结果。ok 为真才算过，detail 写实际观察到的值。"""
    RESULTS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:300]})
    mark = "PASS" if ok else "FAIL"
    print(f"[{mark}] {name}" + (f"  ->  {detail}" if detail and not ok else ""))
    return bool(ok)


class Client:
    """带 cookie 的最小 HTTP 客户端，够用且不引第三方库。"""

    def __init__(self, base):
        self.base = base.rstrip("/")
        self.jar = CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar),
            urllib.request.HTTPRedirectHandler(),
        )

    def raw(self, method, path, data=None, headers=None):
        url = self.base + path
        body = None
        hdrs = {"Accept": "application/json"}
        if data is not None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
        try:
            with self.opener.open(req, timeout=10) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            # 4xx/5xx 也当正常返回读出来，方便断言状态码
            return e.code, e.read().decode("utf-8", "replace")

    def api(self, method, path, data=None):
        status, text = self.raw(method, path, data)
        try:
            return status, json.loads(text)
        except ValueError:
            return status, {"_raw": text[:200]}


def jget(payload, *keys, default=None):
    """安全取值，避免某一层缺字段时脚本自己先崩掉。"""
    cur = payload
    for key in keys:
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return cur


def test_auth(c):
    print("\n== 1. 登录与会话 ==")
    status, _ = c.api("GET", "/api/overview")
    check("未登录访问接口返回 401", status == 401, f"status={status}")

    status, _ = c.raw("GET", "/")
    check("未登录访问首页跳转到登录页", status == 200, f"status={status}（跟随后应为登录页 200）")

    status, body = c.api("POST", "/api/login", {"username": "demo", "password": "wrong-password"})
    check("错误密码返回 401", status == 401, f"status={status}, body={body}")

    status, body = c.api("POST", "/api/login", {"username": "demo", "password": "demo1234"})
    check("正确账号密码登录成功", status == 200 and jget(body, "ok") is True, body)

    status, html = c.raw("GET", "/")
    check("登录后首页可访问", status == 200, f"status={status}")
    check("首页含待办抽屉节点", 'id="todo-drawer"' in html)
    check("首页含待办徽标节点", 'id="todo-badge"' in html)
    # 首屏改成微信式以后，内嵌的是 conversations + thread（不再是 messages 一列平铺）
    check("首页内嵌首屏数据（boot JSON）", '"conversations"' in html and '"overview"' in html)


def test_health(c):
    print("\n== 2. 健康检查 ==")
    status, body = c.api("GET", "/healthz")
    check("健康检查 200", status == 200, f"status={status}")
    check("健康检查 status=ok", jget(body, "status") == "ok", body)
    check(
        "健康检查带钉钉长连接状态",
        isinstance(jget(body, "dingtalk_stream"), dict),
        jget(body, "dingtalk_stream"),
    )


def test_receive(c):
    print("\n== 3. 接收与幂等 ==")
    status, body = c.api("POST", "/api/mock/push", {"platform": "feishu"})
    check("模拟接收飞书消息成功", status == 200 and jget(body, "result") == "accepted", body)
    first_id = jget(body, "message_id")
    check("返回消息 ID", bool(first_id), first_id)

    status, body = c.api("GET", "/api/messages")
    items = jget(body, "items", default=[])
    check("消息列表能看到刚收的消息", any(i["id"] == first_id for i in items), f"count={len(items)}")
    count_before = len(items)

    status, body = c.api("POST", "/api/mock/duplicate", {"platform": "feishu"})
    check("重复投递被识别为 duplicate", jget(body, "result") == "duplicate", body)
    status, body = c.api("GET", "/api/messages")
    check("重复投递没有新增记录", len(jget(body, "items", default=[])) == count_before,
          f"before={count_before}, after={len(jget(body, 'items', default=[]))}")

    status, body = c.api("POST", "/api/mock/push", {"platform": "wecom"})
    check("模拟接收企业微信消息成功", status == 200 and jget(body, "result") == "accepted", body)
    wecom_id = jget(body, "message_id")
    status, body = c.api("GET", f"/api/messages/{wecom_id}")
    check("企业微信消息来源标记正确",
          jget(body, "message", "platform") == "wecom"
          and jget(body, "message", "platform_label") == "企业微信", body)

    status, body = c.api("POST", "/api/mock/push", {"platform": "weibo"})
    check("未接入平台返回 400", status == 400 and jget(body, "code") == "BAD_PLATFORM", body)

    return first_id


def test_detail(c, message_id):
    print("\n== 4. 消息详情 ==")
    status, body = c.api("GET", f"/api/messages/{message_id}")
    check("详情接口 200", status == 200, f"status={status}")
    check("详情含流转记录", isinstance(jget(body, "traces"), list) and len(jget(body, "traces")) >= 1,
          f"traces={len(jget(body, 'traces', default=[]))}")
    check("详情给出可流转目标", "displayed" in (jget(body, "next_states", default=[])),
          jget(body, "next_states"))
    check("详情带中文状态名", jget(body, "status_label") == "已入库", jget(body, "status_label"))

    status, body = c.api("GET", "/api/messages/" + "0" * 32)
    check("不存在的消息返回 404", status == 404, f"status={status}")


def test_flow(c):
    print("\n== 5. 状态流转：展示 → 处理 → 回复 → 确认 ==")
    _, body = c.api("POST", "/api/mock/push", {"platform": "dingtalk"})
    mid = jget(body, "message_id")

    status, body = c.api("GET", f"/api/messages/{mid}")
    check("新消息初始状态为已入库", jget(body, "message", "status") == "stored",
          jget(body, "message", "status"))

    status, body = c.api("POST", f"/api/messages/{mid}/display")
    check("标记已展示", status == 200 and jget(body, "message", "status") == "displayed", body)

    status, body = c.api("POST", f"/api/messages/{mid}/process")
    check("标记已处理", status == 200 and jget(body, "message", "status") == "processed", body)

    status, body = c.api("POST", f"/api/messages/{mid}/confirm")
    check("未回复就确认被拒绝（409）", status == 409 and jget(body, "code") == "ILLEGAL_TRANSITION", body)

    status, body = c.api("POST", f"/api/messages/{mid}/reply", {"text": ""})
    check("空回复内容被拒绝（400）", status == 400, body)

    status, body = c.api("POST", f"/api/messages/{mid}/reply", {"text": "收到，今天下班前给你结论。"})
    check("回复发送成功", status == 200 and jget(body, "result") == "replied", body)
    check("发送后状态为已发送", jget(body, "message", "status") == "replied",
          jget(body, "message", "status"))

    status, body = c.api("POST", f"/api/messages/{mid}/confirm")
    check("确认回执成功", status == 200 and jget(body, "message", "status") == "confirmed", body)

    status, body = c.api("POST", f"/api/messages/{mid}/confirm")
    check("终态再次确认被拒绝（409）", status == 409, body)

    status, body = c.api("GET", f"/api/messages/{mid}")
    actions = [t.get("status") for t in jget(body, "traces", default=[])]
    check("流转记录完整（含发送与确认）",
          "stored" in actions and "replied" in actions and "confirmed" in actions, actions)


def test_failure_path(c):
    print("\n== 6. 发送失败、重试与死信 ==")
    _, body = c.api("POST", "/api/mock/push", {"platform": "feishu"})
    mid = jget(body, "message_id")
    c.api("POST", f"/api/messages/{mid}/display")
    c.api("POST", f"/api/messages/{mid}/process")

    # 开关一：前两次失败、第三次成功，验证重试链路本身
    status, body = c.api("POST", f"/api/messages/{mid}/reply",
                         {"text": "重试后应当成功", "simulate_failure": True})
    check("注入一次失败后仍发送成功", status == 200 and jget(body, "result") == "replied", body)
    status, detail = c.api("GET", f"/api/messages/{mid}")
    actions = [t.get("status") for t in jget(detail, "traces", default=[])]
    check("重试记录出现两次 send_retry", actions.count("send_retry") == 2, actions)

    # 开关二：每次都失败，把重试打满，验证死信
    _, body = c.api("POST", "/api/mock/push", {"platform": "feishu"})
    dead_id = jget(body, "message_id")
    c.api("POST", f"/api/messages/{dead_id}/display")
    c.api("POST", f"/api/messages/{dead_id}/process")

    status, body = c.api("POST", f"/api/messages/{dead_id}/reply",
                         {"text": "这条注定失败", "simulate_dead": True})
    check("打满重试后进入死信", status == 200 and jget(body, "result") == "dead", body)
    check("死信状态为已归档", jget(body, "message", "status") == "dead",
          jget(body, "message", "status"))
    check("失败响应带原因", bool(jget(body, "error")), jget(body, "error"))

    status, body = c.api("GET", f"/api/messages/{dead_id}")
    actions = [t.get("status") for t in jget(body, "traces", default=[])]
    check("死信记录里先有 send_failed 再进 dead", "send_failed" in actions, actions)

    status, _ = c.api("POST", f"/api/messages/{dead_id}/reply", {"text": "再试一次"})
    check("死信消息不能再回复（409）", status == 409, f"status={status}")


def test_todos(c):
    print("\n== 7. 跨平台待办 ==")
    title = f"验收用待办-{int(time.time())}"
    status, body = c.api("POST", "/api/mock/todo", {"platform": "feishu", "title": title})
    check("造一条待办成功", status == 200 and jget(body, "result") == "accepted", body)
    todo_id = jget(body, "message_id")

    status, body = c.api("GET", "/api/todos?state=open")
    titles = [t.get("title") for t in jget(body, "items", default=[])]
    check("待办出现在未完成列表", title in titles, titles[:5])
    check("待办统计 open 计数正确", jget(body, "stats", "open") >= 1, jget(body, "stats"))
    check("待办带平台展示名", all(t.get("platform_label") for t in jget(body, "items", default=[])))
    check("待办 id 与来源消息 id 一致",
          any(t.get("id") == t.get("message_id") for t in jget(body, "items", default=[])))

    status, body = c.api("GET", "/api/todos?platform=dingtalk&state=open")
    check("按平台筛选生效（钉钉下没有这条）",
          title not in [t.get("title") for t in jget(body, "items", default=[])])

    wecom_title = f"企业微信待办-{int(time.time())}"
    status, body = c.api("POST", "/api/mock/todo", {"platform": "wecom", "title": wecom_title})
    check("企业微信待办能造出来", status == 200 and jget(body, "result") == "accepted", body)
    status, body = c.api("GET", "/api/todos?platform=wecom&state=open")
    wecom_todos = jget(body, "items", default=[])
    check("企业微信待办按平台筛得出来",
          any(t.get("title") == wecom_title for t in wecom_todos)
          and all(t.get("platform") == "wecom" for t in wecom_todos), [t.get("title") for t in wecom_todos[:5]])

    status, body = c.api("POST", f"/api/todos/{todo_id}/done")
    check("标记待办完成", status == 200 and jget(body, "todo", "state") == "done", body)

    status, body = c.api("POST", f"/api/todos/{todo_id}/done")
    check("重复标记完成是幂等的", status == 200 and jget(body, "todo", "state") == "done", body)

    status, body = c.api("GET", "/api/todos?state=done")
    check("完成后出现在已完成列表",
          todo_id in [t.get("id") for t in jget(body, "items", default=[])])

    status, _ = c.api("POST", "/api/todos/" + "0" * 32 + "/done")
    check("不存在的待办返回 404", status == 404, f"status={status}")


def test_mock_and_limits(c):
    print("\n== 8. 演示接口与参数防御 ==")
    status, body = c.api("POST", "/api/mock/seed", {"count": 3})
    created = jget(body, "created")
    check("批量灌 3 条演示数据", status == 200 and isinstance(created, list) and len(created) == 3, body)

    status, body = c.api("POST", "/api/mock/seed", {"count": "abc"})
    check("count 非整数返回 400", status == 400, body)

    status, body = c.api("POST", "/api/mock/seed", {"count": 0})
    check("count 越界返回 400", status == 400, body)

    status, body = c.api("GET", "/api/messages?limit=abc")
    check("limit 非法时回落到默认值而不是 500",
          status == 200 and len(jget(body, "items", default=[])) <= 60, f"status={status}")

    status, body = c.api("GET", "/api/messages?limit=100000")
    check("limit 超上限被夹到 200 以内",
          status == 200 and len(jget(body, "items", default=[])) <= 200, f"count={len(jget(body, 'items', default=[]))}")

    status, body = c.api("GET", "/api/messages?platform=feishu")
    check("按平台筛选消息",
          all(i.get("platform") == "feishu" for i in jget(body, "items", default=[])),
          f"count={len(jget(body, 'items', default=[]))}")

    status, body = c.api("GET", "/api/messages?platform=wecom")
    check("企业微信也能单独筛选",
          all(i.get("platform") == "wecom" for i in jget(body, "items", default=[])),
          f"count={len(jget(body, 'items', default=[]))}")

    status, body = c.api("GET", "/api/overview")
    names = [p.get("name") for p in jget(body, "platforms", default=[])]
    check("总览列出三个平台", names == ["feishu", "dingtalk", "wecom"], names)


def test_webhook(c):
    print("\n== 9. 平台回调 ==")
    status, body = c.api("POST", "/webhook/feishu", {"type": "url_verification", "challenge": "abc123"})
    check("飞书地址校验原样回 challenge",
          status == 200 and jget(body, "challenge") == "abc123", body)

    status, body = c.api("POST", "/webhook/feishu", {"type": "event_callback", "event": {}})
    check("模拟模式下未签名回调被拒（403）", status == 403, f"status={status}, body={body}")

    status, body = c.api("POST", "/webhook/wecom", {"msgid": "m1"})
    # 没配 Token 时被未签名闸门拦成 403；配了 Token 时改成按官方规则验签，
    # 空签名同样进不来，只是错误码变成 400。两种都算「拒收」，这里都接受。
    check("企业微信未签名回调被拒（403 或验签 400）",
          status in (403, 400), f"status={status}")

    # 企业微信保存回调地址时会先 GET 一次带 echostr 的校验，
    # 这里只验路由存在且缺参数时是 400（不是 500），真正的解密在单测里用真密文覆盖。
    status, body = c.api("GET", "/webhook/wecom")
    check("企业微信 GET 校验口存在且缺参数回 400",
          status == 400 and "echo failed" in (jget(body, "_raw") or ""), f"status={status}, body={body}")

    status, body = c.api("GET", "/webhook/feishu")
    check("非企业微信平台不走 GET 校验（405）", status == 405, f"status={status}")

    status, body = c.api("POST", "/webhook/weibo", {})
    check("未接入平台的回调不会被当成成功（mock 下先被未签名闸门拦）",
          status == 403 and "UMM_ALLOW_UNSIGNED_WEBHOOK" in (jget(body, "msg") or ""),
          f"status={status}, body={body}")


def test_sse(c):
    print("\n== 10. SSE 实时推送 ==")
    events = []
    errors = []

    def reader():
        try:
            req = urllib.request.Request(c.base + "/api/stream", headers={"Accept": "text/event-stream"})
            with c.opener.open(req, timeout=8) as resp:
                deadline = time.time() + 7
                while time.time() < deadline:
                    line = resp.readline().decode("utf-8", "replace").strip()
                    if line.startswith("data:"):
                        events.append(line[5:].strip())
        except Exception as e:  # 超时断开属于预期
            errors.append(repr(e))

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    time.sleep(1.0)
    c.api("POST", "/api/mock/push", {"platform": "feishu"})
    time.sleep(0.6)
    c.api("POST", "/api/mock/todo", {"platform": "dingtalk"})
    t.join(timeout=9)

    joined = " ".join(events)
    check("SSE 收到事件流", len(events) >= 2, f"events={len(events)}, errors={errors[:1]}")
    check("SSE 里有 message 类事件", '"type": "message"' in joined or '"type":"message"' in joined,
          joined[:200])
    check("SSE 里有 todo 类事件", '"type": "todo"' in joined or '"type":"todo"' in joined,
          joined[:200])


def test_reset_and_logout(c):
    print("\n== 11. 清库与退出 ==")
    status, body = c.api("POST", "/api/reset")
    check("清空演示数据成功", status == 200 and jget(body, "ok") is True, body)

    status, body = c.api("GET", "/api/overview")
    check("清库后消息数为 0", jget(body, "stats", "total") == 0, jget(body, "stats"))
    check("清库后待办统计归零",
          jget(body, "todos", "open") == 0 and jget(body, "todos", "done") == 0, jget(body, "todos"))

    status, body = c.api("POST", "/api/logout")
    check("退出登录成功", status == 200, body)

    status, _ = c.api("GET", "/api/overview")
    check("退出后接口回到 401", status == 401, f"status={status}")


def main():
    parser = argparse.ArgumentParser(description="统一消息管理端到端功能验收")
    # --base 故意没有默认值：这个脚本会「清空重来」，默认打到 8000 就等于
    # 把正在演示的库顺手洗了。必须显式给地址，逼人先想清楚打的是哪个实例。
    parser.add_argument("--base", required=True, help="服务地址，如 http://127.0.0.1:8023（会清空该实例的数据）")
    parser.add_argument("--report", help="把结果另存为 JSON 的路径")
    args = parser.parse_args()

    print(f"目标实例：{args.base}")
    print("注意：本脚本会调用 /api/reset 清空该实例的消息与待办，别对着演示库跑。\n")

    c = Client(args.base)
    started = time.time()

    test_auth(c)
    test_health(c)
    mid = test_receive(c)
    test_detail(c, mid)
    test_flow(c)
    test_failure_path(c)
    test_todos(c)
    test_mock_and_limits(c)
    test_webhook(c)
    test_sse(c)
    test_reset_and_logout(c)

    passed = sum(1 for r in RESULTS if r["ok"])
    failed = [r for r in RESULTS if not r["ok"]]
    print("\n" + "=" * 56)
    print(f"共 {len(RESULTS)} 项检查，通过 {passed} 项，失败 {len(failed)} 项，耗时 {time.time() - started:.1f}s")
    for r in failed:
        print(f"  FAIL  {r['name']}  ->  {r['detail']}")
    print("=" * 56)

    if args.report:
        with open(args.report, "w", encoding="utf-8") as f:
            json.dump(
                {"base": args.base, "passed": passed, "total": len(RESULTS), "results": RESULTS},
                f, ensure_ascii=False, indent=2,
            )
        print(f"结果已写入 {args.report}")

    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
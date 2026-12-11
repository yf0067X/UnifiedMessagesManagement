"""应用入口。

启动：
    python app.py

然后打开 http://127.0.0.1:8000 ，用 demo / demo1234 登录。

接口分三组：
    /api/*        页面用的 JSON 接口
    /api/stream   SSE 实时推送
    /webhook/*    平台回调入口，接真平台时填到开放平台后台
"""

import json
import os
import queue
import secrets
import threading
import time
import webbrowser
from functools import wraps

from flask import Flask, Response, jsonify, redirect, render_template, request, session

import config
from adapters.dingtalk_stream import get_runner as get_stream_runner
from adapters.wecom import parse_xml as parse_wecom_xml
from core import bus, service, state_machine, store


# 后台线程只起一次：工厂可能被多次调用（测试、热重载），不能每次都再拉一条线程。
_bg_lock = threading.Lock()
_bg_started = False


def _start_background_threads() -> None:
    """拉起与 Web 请求无关的后台线程：模拟推送滴答、钉钉长连接。

    放在工厂里而不是只写在 ``__main__`` 下，是为了生产用 gunicorn 等 WSGI
    服务器拉起时，钉钉长连接也能跟着启动；``python app.py`` 本地开发同样走这里。
    """
    global _bg_started
    with _bg_lock:
        if _bg_started:
            return
        _bg_started = True

    threading.Thread(target=_mock_ticker, daemon=True).start()
    # 只有真实模式才去连钉钉 Stream。mock 实例只做演示收模拟消息，
    # 不该用生产凭证额外开一条真实长连接——同一 appKey 多一条连接既多余，
    # 还可能把真实回调分流到演示库里。
    if config.DINGTALK_STREAM_ENABLED and config.MODE == "real":
        get_stream_runner().start()


def create_app() -> Flask:
    app = Flask(__name__, template_folder="web/templates", static_folder="web/static")
    # 会话签名密钥。多实例部署时必须固定，否则各副本密钥不同，
    # 用户在负载均衡后端会反复被踢下线。
    app.secret_key = os.getenv("UMM_SECRET_KEY") or secrets.token_hex(16)
    app.permanent_session_lifetime = 60 * 60 * 8

    store.init_db()

    def _decorate(item: dict) -> None:
        """给列表项补上界面要用的显示字段，一次改齐，别在每个接口里各写一遍。"""
        service.decorate_message(item)

    def _fail(e: Exception, action: str):
        """状态类接口的异常出口。

        异常原文只进日志：KeyError 会带内部消息 ID，RuntimeError 会带实现细节，
        直接回给前端既不安全也没什么用。用户看到的是一句能照着操作的话。
        """
        if isinstance(e, KeyError):
            return jsonify({"ok": False, "code": "NOT_FOUND", "error": "消息不存在或已被清理"}), 404
        if isinstance(e, state_machine.IllegalTransition):
            # 这条文案由状态机生成，只含状态中文名，可以原样展示
            return jsonify({"ok": False, "code": "ILLEGAL_TRANSITION", "error": str(e)}), 409
        app.logger.exception("%s 失败", action)
        return jsonify({"ok": False, "code": "INTERNAL", "error": f"{action}失败，请稍后重试"}), 400

    # ------------------------------------------------------------ 登录
    def login_required(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not session.get("user"):
                return jsonify({"error": "未登录或会话已失效", "code": "AUTH_REQUIRED"}), 401
            last = session.get("last_active", 0)
            if time.time() - last > config.SESSION_TIMEOUT_MINUTES * 60:
                session.clear()
                return jsonify({"error": "会话空闲超时，请重新登录", "code": "AUTH_TIMEOUT"}), 401
            session["last_active"] = time.time()
            return fn(*args, **kwargs)
        return wrapper

    @app.post("/api/login")
    def api_login():
        data = request.get_json(silent=True) or {}
        if data.get("username") == config.DEMO_USER and data.get("password") == config.DEMO_PASSWORD:
            session.permanent = True
            session["user"] = data["username"]
            session["last_active"] = time.time()
            return jsonify({"ok": True, "user": data["username"]})
        return jsonify({"ok": False, "error": "账号或密码不正确"}), 401

    @app.post("/api/logout")
    def api_logout():
        session.clear()
        return jsonify({"ok": True})

    @app.get("/demo")
    def demo_entry():
        """一键进入演示界面。

        只在 mock 模式下开放，接真平台后自动 403，避免成为绕过登录的口子。
        """
        if config.MODE != "mock":
            return "演示入口仅在模拟模式下开放", 403
        session.permanent = True
        session["user"] = config.DEMO_USER
        session["last_active"] = time.time()
        return redirect("/")

    # ------------------------------------------------------------ 页面
    @app.get("/")
    def index():
        """首屏数据由服务端直接渲染进去，打开就有内容，不需要等前端再拉一遍。

        首屏给的是「会话列表 + 第一个会话的完整对话」，和微信打开就是最近聊天一样；
        消息、详情都挂在这个会话里，前端不用再单独拉一次。
        """
        boot = None
        if session.get("user"):
            conversations = service.list_conversations()
            thread = None
            if conversations:
                first = conversations[0]
                thread = service.conversation_thread(first["platform"], first["conversation_id"])

            boot = {"conversations": conversations, "thread": thread,
                    "overview": service.state_snapshot(),
                    "todos": service.list_todos(limit=50)}

        boot_json = json.dumps(boot, ensure_ascii=False).replace("</", "<\\/") if boot else "null"
        # 状态筛选项直接由状态机标签生成，避免前端自己维护一份会漂移的中文名
        status_options = [(key, label) for key, label in config.STATUS_LABEL.items()]
        return render_template("index.html", mode=config.MODE, boot_json=boot_json,
                               status_options=status_options)

    # ------------------------------------------------------------ 数据接口
    @app.get("/api/overview")
    @login_required
    def api_overview():
        return jsonify(service.state_snapshot())

    @app.get("/api/messages")
    @login_required
    def api_messages():
        platform = request.args.get("platform") or None
        status = request.args.get("status") or None
        # 参数来自 URL，写错了不能让接口 500；也不允许一次拉全表
        try:
            limit = int(request.args.get("limit", 60))
        except (TypeError, ValueError):
            limit = 60
        limit = max(1, min(limit, 200))
        items = store.list_messages(platform=platform, status=status, limit=limit)
        for item in items:
            _decorate(item)
        return jsonify({"items": items, "count": len(items)})

    @app.get("/api/messages/<message_id>")
    @login_required
    def api_message_detail(message_id):
        message = store.get_message(message_id)
        if not message:
            return jsonify({"error": "消息不存在"}), 404
        _decorate(message)
        return jsonify({
            "message": message,
            "traces": store.get_traces(message_id),
            "next_states": state_machine.next_states(message["status"]),
            "status_label": config.STATUS_LABEL.get(message["status"], message["status"]),
        })

    # ------------------------------------------------------------ 会话（微信式收件箱）
    @app.get("/api/conversations")
    @login_required
    def api_conversations():
        platform = request.args.get("platform") or None
        try:
            limit = int(request.args.get("limit", 200))
        except (TypeError, ValueError):
            limit = 200
        limit = max(1, min(limit, 500))
        items = service.list_conversations(platform=platform, limit=limit)
        return jsonify({
            "items": items,
            "count": len(items),
            "unread": sum(i["unread"] for i in items),
            "pending": sum(i["pending"] for i in items),
        })

    @app.get("/api/conversations/thread")
    @login_required
    def api_conversation_thread():
        platform = request.args.get("platform") or ""
        conversation_id = request.args.get("conversation_id") or ""
        if not platform or not conversation_id:
            return jsonify({"error": "缺少 platform 或 conversation_id"}), 400
        try:
            return jsonify(service.conversation_thread(platform, conversation_id))
        except KeyError:
            return jsonify({"error": "会话不存在或已被清理"}), 404

    @app.post("/api/conversations/read")
    @login_required
    def api_conversation_read():
        data = request.get_json(silent=True) or {}
        platform, conversation_id = data.get("platform"), data.get("conversation_id")
        if not platform or not conversation_id:
            return jsonify({"ok": False, "error": "缺少 platform 或 conversation_id"}), 400
        try:
            return jsonify({"ok": True, **service.mark_conversation_read(platform, conversation_id)})
        except Exception as e:
            return _fail(e, "标记会话已读")

    @app.post("/api/conversations/reply")
    @login_required
    def api_conversation_reply():
        """聊天窗口的发送按钮。

        有未回的入站消息就挂上去走完整闭环，没有就当「继续对话」直接发，
        像微信一样随时可以接着说一句。
        """
        data = request.get_json(silent=True) or {}
        platform, conversation_id = data.get("platform"), data.get("conversation_id")
        text = (data.get("text") or "").strip()
        if not platform or not conversation_id:
            return jsonify({"ok": False, "error": "缺少 platform 或 conversation_id"}), 400
        if not text:
            return jsonify({"ok": False, "error": "回复内容不能为空"}), 400
        try:
            result = service.send_in_conversation(
                platform,
                conversation_id,
                text,
                message_id=data.get("message_id") or None,
                simulate_failure=bool(data.get("simulate_failure")),
                simulate_dead=bool(data.get("simulate_dead")),
            )
            ok = result.get("result") == "replied"
            body = {"ok": ok, **result}
            if not ok:
                body.setdefault("error", "发送失败")
            return jsonify(body)
        except Exception as e:
            return _fail(e, "发送回复")

    @app.post("/api/conversations/direct")
    @login_required
    def api_conversation_direct():
        """主动给某位通讯录成员发起私聊：不依赖已有入站会话，按平台标识定向发出。"""
        data = request.get_json(silent=True) or {}
        platform = data.get("platform")
        receiver_id = (data.get("receiver_id") or "").strip()
        receiver_name = (data.get("receiver_name") or "").strip()
        text = (data.get("text") or "").strip()
        if not platform or not receiver_id:
            return jsonify({"ok": False, "error": "缺少平台或收件人标识（open_id / staffId / userid）"}), 400
        if not text:
            return jsonify({"ok": False, "error": "消息内容不能为空"}), 400
        try:
            result = service.start_direct(platform, receiver_id, receiver_name, text)
            ok = result.get("result") == "replied"
            body = {"ok": ok, **result}
            if not ok:
                body.setdefault("error", "发送失败")
            return jsonify(body)
        except service.ReceiveError as e:
            return jsonify({"ok": False, "code": "BAD_REQUEST", "stage": e.stage, "error": e.reason}), 400
        except Exception as e:
            return _fail(e, "发起私聊")

    # ------------------------------------------------------------ 待办聚合
    @app.get("/api/todos")
    @login_required
    def api_todos():
        platform = request.args.get("platform") or None
        state = request.args.get("state") or None
        try:
            limit = int(request.args.get("limit", 100))
        except (TypeError, ValueError):
            limit = 100
        limit = max(1, min(limit, 500))
        items = service.list_todos(platform=platform, state=state, limit=limit)
        return jsonify({"items": items, "count": len(items), "stats": store.todo_stats()})

    @app.post("/api/todos/<todo_id>/done")
    @login_required
    def api_todo_done(todo_id):
        try:
            todo = service.complete_todo(todo_id)
        except Exception as e:
            return _fail(e, "完成待办")
        return jsonify({"ok": True, "todo": todo, "stats": store.todo_stats()})

    # ------------------------------------------------------------ 状态推进
    @app.post("/api/messages/<message_id>/display")
    @login_required
    def api_display(message_id):
        try:
            return jsonify({"ok": True, "message": service.display(message_id)})
        except Exception as e:
            return _fail(e, "打开消息")

    @app.post("/api/messages/<message_id>/process")
    @login_required
    def api_process(message_id):
        try:
            return jsonify({"ok": True, "message": service.process(message_id)})
        except Exception as e:
            return _fail(e, "标记已处理")

    @app.post("/api/messages/<message_id>/reply")
    @login_required
    def api_reply(message_id):
        data = request.get_json(silent=True) or {}
        text = (data.get("text") or "").strip()
        if not text:
            return jsonify({"ok": False, "error": "回复内容不能为空"}), 400
        try:
            result = service.reply(
                message_id,
                text,
                simulate_failure=bool(data.get("simulate_failure")),
                simulate_dead=bool(data.get("simulate_dead")),
            )
            return jsonify({"ok": result["result"] == "replied", **result})
        except Exception as e:
            return _fail(e, "发送回复")

    @app.post("/api/messages/<message_id>/confirm")
    @login_required
    def api_confirm(message_id):
        try:
            return jsonify({"ok": True, "message": service.confirm(message_id)})
        except Exception as e:
            return _fail(e, "确认回执")

    # ------------------------------------------------------------ 演示操作
    @app.post("/api/mock/push")
    @login_required
    def api_mock_push():
        data = request.get_json(silent=True) or {}
        # 前端可以点名让「某位同事」发一条，用来演示一个收件人同时收到很多人的消息。
        # 名字和内容都是外部输入，截断一下，别让超长串写进库、撑爆页面。
        sender = str(data.get("sender") or "").strip()[:20]
        text = str(data.get("text") or "").strip()[:1000]
        try:
            return jsonify(service.receive_mock(
                data.get("platform"),
                sender_name=sender or None,
                text=text or None,
            ))
        except service.ReceiveError as e:
            # 平台名写错（比如填了还没接入的 weibo）是参数问题，不是服务器故障
            return jsonify({"ok": False, "code": "BAD_PLATFORM", "stage": e.stage, "error": e.reason}), 400

    @app.post("/api/mock/duplicate")
    @login_required
    def api_mock_duplicate():
        data = request.get_json(silent=True) or {}
        try:
            return jsonify(service.duplicate_demo(data.get("platform", "feishu")))
        except service.ReceiveError as e:
            return jsonify({"ok": False, "code": "BAD_PLATFORM", "stage": e.stage, "error": e.reason}), 400

    @app.post("/api/mock/todo")
    @login_required
    def api_mock_todo():
        data = request.get_json(silent=True) or {}
        platform = data.get("platform") or "feishu"
        title = (data.get("title") or "").strip() or None
        try:
            return jsonify(service.create_mock_todo(platform, title))
        except service.ReceiveError as e:
            return jsonify({"ok": False, "code": "BAD_PLATFORM", "stage": e.stage, "error": e.reason}), 400

    @app.post("/api/mock/seed")
    @login_required
    def api_mock_seed():
        data = request.get_json(silent=True) or {}
        # 和 /api/messages 的 limit 一个思路：URL 或表单里的参数不可信，
        # 写错了要给明确的原因，不能让接口 500
        try:
            count = int(data.get("count", 5))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "count 必须是整数"}), 400
        if not 1 <= count <= 50:
            return jsonify({"ok": False, "error": "count 必须在 1 到 50 之间"}), 400
        return jsonify({"created": service.seed_demo(count)})

    @app.post("/api/reset")
    @login_required
    def api_reset():
        # 清库前先留一份快照：真实平台发进来的消息删掉就找不回来了，
        # 而「清空重来」是演示时最容易被顺手按下的按钮。
        backup = store.backup_database()
        store.reset_demo_data()
        return jsonify({"ok": True, "backup": backup})

    # ------------------------------------------------------------ SSE
    @app.get("/api/stream")
    @login_required
    def api_stream():
        def generate():
            q = bus.subscribe()
            try:
                yield "retry: 3000\n\n"
                while True:
                    try:
                        event = q.get(timeout=15)
                        yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                    except queue.Empty:
                        yield ": keep-alive\n\n"
            finally:
                bus.unsubscribe(q)

        return Response(
            generate(),
            mimetype="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )

    # ------------------------------------------------------------ 平台回调
    @app.get("/webhook/<platform>")
    def webhook_verify(platform):
        """企业微信保存回调地址时会先 GET 一次带 echostr 的校验。

        必须按官方规则解密后把明文原样吐回去，否则后台一直提示「回调地址校验失败」，
        地址根本存不下来。飞书用 POST 里的 url_verification 做这件事，所以只有企微需要 GET。
        """
        adapter = service.ADAPTERS.get(platform)
        if not adapter:
            return Response("unknown platform", status=404, mimetype="text/plain")
        if platform != "wecom":
            return Response("该平台不支持 GET 校验，请用 POST 回调", status=405, mimetype="text/plain")
        try:
            return Response(adapter.echo(request.args.to_dict()), mimetype="text/plain")
        except Exception as e:
            return Response(f"echo failed: {e}", status=400, mimetype="text/plain")

    @app.post("/webhook/<platform>")
    def webhook(platform):
        """真实平台把事件推到这里。飞书填回调地址、钉钉配机器人时用这个路径。"""
        payload = request.get_json(silent=True)

        # 企业微信 POST 的是 XML（Content-Type: text/xml），不是 JSON，
        # 所以 JSON 解析不到时按 XML 再试一次，别把正常回调当成空包丢掉。
        if payload is None:
            raw = (request.get_data(cache=True) or b"").decode("utf-8", "replace").strip()
            if raw.startswith("<"):
                try:
                    payload = parse_wecom_xml(raw)
                except ValueError as e:
                    return jsonify({"code": -1, "msg": str(e)}), 400
            else:
                payload = {}

        # 企业微信把 msg_signature / timestamp / nonce 放在 URL 参数上，
        # 正文只有 <Encrypt>，不合并进来验签永远缺三项。
        payload = {**request.args.to_dict(), **payload}

        # 飞书保存回调地址时会先发一次 url_verification，必须原样回 challenge，
        # 否则开放平台后台一直提示「请求地址校验失败」，地址存不下来。
        if payload.get("type") == "url_verification":
            return jsonify({"challenge": payload.get("challenge", "")})

        # 模拟模式下适配器不做真实验签，等于任何 POST 都能入库。端口一旦暴露
        # （Docker 默认绑 0.0.0.0）就成了公开灌库口子，所以默认拒收，
        # 确实要演示时用 UMM_ALLOW_UNSIGNED_WEBHOOK=1 显式打开。
        # 企业微信是例外：配了 Token + EncodingAESKey 后它走的是官方真验签，
        # 属于真实回调，不该被这个开关挡住（否则真实接收永远只能演练）。
        wecom_can_verify = platform == "wecom" and bool(config.WECOM.get("token"))
        if config.MODE == "mock" and not config.ALLOW_UNSIGNED_WEBHOOK and not wecom_can_verify:
            return jsonify({
                "code": -1,
                "msg": "模拟模式下未签名回调默认关闭；如确需演示请设置 UMM_ALLOW_UNSIGNED_WEBHOOK=1",
            }), 403

        try:
            result = service.receive(platform, payload, dict(request.headers))
        except service.ReceiveError as e:
            return jsonify({"code": -1, "msg": e.reason}), 400

        # 企业微信只认 200 + 正文 "success"（或空），回 JSON 会被当成失败不停重推
        if platform == "wecom":
            return Response("success", mimetype="text/plain")

        if result["result"] == "duplicate":
            return jsonify({"code": 0, "msg": "duplicate"})
        return jsonify({"code": 0, "msg": "ok"})

    @app.get("/healthz")
    def healthz():
        """健康检查，Docker 的 HEALTHCHECK 和部署演练都靠它。

        dingtalk_stream 这截用来确认长连接死没死：
        running=false 且 missing 有内容，说明开关开了但凭证或依赖没到位。
        """
        return jsonify({
            "status": "ok",
            "mode": config.MODE,
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "dingtalk_stream": get_stream_runner().status(),
        })

    _start_background_threads()
    return app


def _mock_ticker() -> None:
    """开启自动推送时，按间隔往系统里灌模拟消息。"""
    while True:
        time.sleep(config.MOCK_INTERVAL_SECONDS)
        if config.MODE == "mock" and os.getenv("UMM_AUTO_PUSH", "0") == "1":
            try:
                service.receive_mock()
            except Exception:
                pass


def _open_browser_later(url: str, delay: float = 1.5) -> None:
    """稍等一秒半再开浏览器，避免页面先到、服务还没监听。

    只有本地双击启动脚本时才开（UMM_OPEN_BROWSER=1），服务器上不打扰。
    """

    def run() -> None:
        time.sleep(delay)
        try:
            webbrowser.open(url)
        except Exception:
            pass  # 打不开浏览器不影响服务本身

    threading.Thread(target=run, daemon=True).start()


if __name__ == "__main__":
    app = create_app()

    # 藏掉 Server 头里的 Werkzeug/Python 版本号：没必要把「我用的是哪个框架哪个解释器」
    # 主动告诉外面，扫漏洞的脚本就是拿这个来对号的。
    from werkzeug.serving import WSGIRequestHandler
    WSGIRequestHandler.server_version = "umm"
    WSGIRequestHandler.sys_version = ""

    # 只在模拟模式灌演示数据。这里判的是「库空不空」，不是先清再灌：
    # 长连接收到的真实消息和 MODE 无关（模拟模式下也开着 Stream），
    # 以前无条件清库，一重启就把真人发来的消息连锅端了。
    # 需要干净的演示状态，网页上点「清空重来」，走 /api/reset。
    if config.MODE == "mock":
        if store.stats()["total"] == 0:
            service.seed_demo(6)
        else:
            print("库里已有数据，跳过演示数据注入；要干净演示态请点「清空重来」")
    else:
        print("真实模式启动，保留已有数据，不重置演示库")

    # 模拟推送滴答、钉钉长连接已在 create_app() 里按单次守卫拉起，这里不重复起线程。

    print(f"统一消息管理入口已启动：http://{config.HOST}:{config.PORT}")
    print(f"运行模式：{config.MODE}   演示账号：{config.DEMO_USER} / {config.DEMO_PASSWORD}")

    if os.getenv("UMM_OPEN_BROWSER", "0") == "1":
        _open_browser_later(f"http://{config.HOST}:{config.PORT}")

    app.run(host=config.HOST, port=config.PORT, threaded=True, debug=False)

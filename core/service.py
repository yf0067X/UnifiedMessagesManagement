"""核心服务层。

所有业务动作都从这里进，Adapter 只负责跟平台通信。
一条消息走完的流程：

    接收 → 验签 → 解析 → 格式校验 → 去重入库 → 推送前端 → 展示 → 处理 → 回复 → 发送 → 回执确认

每一步都会往事件总线发一条 pipeline 事件，前端据此按顺序点亮流程图上的节点。
"""

import random
import time
import uuid

import config
from adapters.dingtalk import DingTalkAdapter
from adapters.feishu import FeishuAdapter
from adapters.wecom import WeComAdapter
from adapters import mock_feed
from core import bus, schema, state_machine, store
from core.schema import now_iso

# 适配器注册表。新增平台只要写一个 Adapter 挂在这里，
# 前端平台筛选、统计卡片、演示数据都会自动带上它。
ADAPTERS = {
    "feishu": FeishuAdapter(),
    "dingtalk": DingTalkAdapter(),
    "wecom": WeComAdapter(),
}


class ReceiveError(Exception):
    """接收环节出错，携带出错阶段，方便前端定位。"""

    def __init__(self, stage: str, reason: str):
        super().__init__(reason)
        self.stage = stage
        self.reason = reason


# 回复实际走了哪条通道，界面上直接给人看
CHANNEL_LABEL = {
    "session": "原会话",
    "single": "机器人单聊",
    "app": "应用会话",
    "webhook": "群机器人",
    "work_notice": "工作通知",
    "mock": "模拟通道",
}

# 还能继续回复的状态。已发送/已确认/已归档/已忽略都不在里头。
REPLYABLE_STATUS = {"received", "stored", "displayed", "processed", "send_failed"}


def decorate_message(item: dict) -> None:
    """补上界面要用的显示字段，列表、详情、会话线程共用一套。"""
    item["summary"] = schema.summary(item)
    item["status_label"] = config.STATUS_LABEL.get(item["status"], item["status"])
    item["platform_label"] = config.PLATFORM_LABEL.get(item["platform"], item["platform"])
    item["platform_color"] = config.PLATFORM_COLOR.get(item["platform"], "#888")


def _emit(stage: str, status: str, message_id: str = "", detail: str = "") -> None:
    bus.publish({
        "type": "pipeline",
        "stage": stage,
        "status": status,
        "message_id": message_id,
        "detail": detail,
        "at": now_iso(),
    })


# ------------------------------------------------------------------ 接收

def _require_adapter(platform: str | None):
    """取适配器，取不到就按「验签阶段未知平台」报错。

    演示接口也走这里：以前 receive_mock 直接拿平台名去查演示数据，
    传个没接入的 weibo 会抛 KeyError，页面看到的是 500。
    """
    adapter = ADAPTERS.get(platform or "")
    if not adapter:
        _emit("verify", "fail", "", f"未知平台 {platform}")
        raise ReceiveError("verify", f"未知平台 {platform}")
    return adapter


def receive(platform: str, payload: dict, headers: dict | None = None,
            preparsed: bool = False, trusted: bool = False) -> dict:
    """处理一次平台回调。返回处理结果，给 webhook 接口直接响应。

    preparsed=True 表示 payload 已经是内部标准格式（模拟数据和测试用），
    不再走 adapter.parse，避免把标准格式当成平台原始事件再解析一遍。

    trusted=True 表示这条消息来自已经认证的长连接（钉钉 Stream）。
    HTTP 回调那套 timestamp + sign 签名是给「平台主动 POST 到你的公网地址」用的，
    长连接里根本没有这些 header，硬验会全部拒掉。长连接的身份在建立连接时
    用 clientSecret 换 ticket 就已经验过了，这里不必重复验。
    只有真的是已认证的长连接通道才能传 True，webhook 入口一律不传。
    """
    adapter = _require_adapter(platform)

    # 1. 验签
    _emit("verify", "start")
    if trusted:
        _emit("verify", "ok", "", "长连接通道，建连时已用 ticket 认证")
    elif not adapter.verify(payload, headers or {}):
        _emit("verify", "fail", "", "签名校验未通过")
        raise ReceiveError("verify", "签名校验未通过")
    else:
        _emit("verify", "ok")

    # 2. 解析成标准格式
    _emit("parse", "start")
    if preparsed:
        message = payload
    else:
        try:
            message = adapter.parse(payload)
        except Exception as e:
            _emit("parse", "fail", "", f"解析异常：{e}")
            raise ReceiveError("parse", f"解析异常：{e}")

    # 3. 格式校验。校验不过不丢，进 parse_failed 等人工处理
    ok, reason = schema.validate(message)
    if not ok:
        if store.stats()["by_status"].get("parse_failed", 0) >= config.PARSE_FAILED_LIMIT:
            # 留一条也不留就是无上限堆积，等于把库交给外面的人写
            _emit("parse", "fail", "", f"{reason}；解析失败队列已满，直接拒绝")
            return {"result": "rejected", "message_id": "", "reason": "解析失败消息过多，已停止入库"}
        message["status"] = "parse_failed"
        store.insert_message(message)
        _emit("parse", "fail", message["id"], reason)
        bus.publish({"type": "message", "payload": message})
        return {"result": "parse_failed", "message_id": message["id"], "reason": reason}

    _emit("parse", "ok", message["id"])

    # 4. 幂等去重入库
    _emit("dedupe", "start", message["id"])
    inserted = store.insert_message(message)
    if not inserted:
        store.log_duplicate(message["event_id"])
        _emit("dedupe", "fail", message["id"], "重复事件，已丢弃")
        return {"result": "duplicate", "message_id": "", "reason": "同一平台事件已处理过"}

    _emit("dedupe", "ok", message["id"], "首次到达")

    # 5. 解析通过，状态推进到已入库
    message = store.transition(message["id"], "stored", "解析通过，去重后入库")
    _emit("store", "ok", message["id"])

    # 待办类消息顺手收进跨平台清单，前端不用再单独拉一次平台接口
    if message["msg_type"] == "todo" and store.upsert_todo(message):
        bus.publish({"type": "todo", "payload": store.get_todo(message["id"])})

    # 6. 推送前端
    _emit("push", "start", message["id"])
    bus.publish({"type": "message", "payload": message})
    _emit("push", "ok", message["id"])

    return {"result": "accepted", "message_id": message["id"], "status": message["status"]}


def receive_mock(platform: str | None = None, sender_name: str | None = None,
                 text: str | None = None) -> dict:
    """演示用：造一条模拟事件走完整接收流程。不指定平台就三个平台随机来一条。

    这条事件是本进程自己造的，不是平台 POST 进来的，所以走 trusted：一旦某个平台
    （比如企业微信）配了真实 Token，回调口就必须真验签，而模拟事件本来就没有签名，
    不标 trusted 的话「点一下模拟新消息」会直接失败。

    sender_name 有值时按指定的人的来信造，返回里额外带上 conversation，
    前端可以直接跳到他那个会话里——演示「很多人同时发消息」用。
    """
    platform = platform or random.choice(list(ADAPTERS))
    _require_adapter(platform)
    payload = mock_feed.make_event(platform, sender_name=sender_name, text=text)
    result = receive(platform, payload, {}, preparsed=True, trusted=True)
    result["conversation"] = payload["conversation"]
    return result


def duplicate_demo(platform: str) -> dict:
    """演示幂等：拿最近一条消息的 event_id 再投一次，应该被丢弃。"""
    _require_adapter(platform)
    messages = store.list_messages(platform=platform, limit=1)
    if not messages:
        return {"result": "empty", "reason": "该平台还没有消息"}

    dup = mock_feed.make_duplicate(platform, messages[0])
    return receive(platform, dup, {}, preparsed=True, trusted=True)


# ------------------------------------------------------------------ 展示与处理

def display(message_id: str) -> dict:
    """前端拉到这条消息了，状态从 stored 推进到 displayed。

    已经推进过的消息直接返回当前状态，不报错。前端会因为重复点击、
    SSE 刷新等原因多次调用，这种重复请求不该让用户看到红字。
    """
    message = store.get_message(message_id)
    if not message:
        raise KeyError(f"消息 {message_id} 不存在")
    if message["status"] != "stored":
        return message
    return store.transition(message_id, "displayed", "前端已展示该消息")


def process(message_id: str) -> dict:
    """用户读过了，标记为已处理。

    如果消息还停在 stored（用户直接从列表点了「标记已处理」，没经过详情页），
    先补一次展示，再推进到已处理，否则状态机会拒绝 stored→processed。
    """
    message = store.get_message(message_id)
    if not message:
        raise KeyError(f"消息 {message_id} 不存在")
    if message["status"] == "processed":
        return message
    if message["status"] == "stored":
        store.transition(message_id, "displayed", "用户打开详情，视为已展示")
    return store.transition(message_id, "processed", "用户已阅读并处理")


# ------------------------------------------------------------------ 回复发送

def reply(message_id: str, text: str, simulate_failure: bool = False, simulate_dead: bool = False) -> dict:
    """在统一入口回复一条消息，这整个动作就是闭环里最容易断的一环。

    步骤：状态进 replying → 调平台 API → 成功进 replied，失败进 send_failed 并重试。

    两个演示开关：
    - simulate_failure：前两次故意失败，第三次成功，用来看重试链路；
    - simulate_dead：每次调用都失败，把 5 次重试打满，用来看死信路径
      （replying → send_failed → dead，少一步就会抛 IllegalTransition）。
    """
    message = store.get_message(message_id)
    if not message:
        raise KeyError(f"消息 {message_id} 不存在")

    # 已回复/已确认/已归档/已忽略的消息不再走回复流程。
    # 状态机本身也会拒掉这类跳转，但这里提前拦一道，给出能照着操作的人话提示，
    # 而不是让前端只看到一句「已发送 不能直接变成 回复中」。
    if message["status"] in {"replied", "confirmed", "dead", "ignored"}:
        label = config.STATUS_LABEL.get(message["status"], message["status"])
        raise state_machine.IllegalTransition(
            f"该消息当前为「{label}」，不能再重复回复；如需补充说明，请在原会话直接跟进"
        )

    # 用户很可能没点「标记已处理」，看到消息就直接写回复。
    # 状态机不允许 stored/displayed → replying，硬转会抛 409，页面上只剩一句红字。
    # 这里补上缺的两步，和 process() 的处理方式保持一致。
    if message["status"] == "stored":
        store.transition(message_id, "displayed", "用户打开详情，视为已展示")
        message = store.get_message(message_id)
    if message["status"] == "displayed":
        message = store.transition(message_id, "processed", "用户直接回复，视为已处理")

    adapter = ADAPTERS[message["platform"]]
    store.transition(message_id, "replying", f"提交回复：{text[:20]}…" if len(text) > 20 else f"提交回复：{text}")
    _emit("send", "start", message_id, f"发往{config.PLATFORM_LABEL[message['platform']]}")

    result = _send_with_retry(adapter, message, text, simulate_failure, simulate_dead)

    if result["ok"]:
        # 通道名写进流水线：演示时能直接看出这条回复是回到原会话了，
        # 还是降级走了群机器人——两者的业务含义不一样。
        channel = result.get("channel", "")
        label = CHANNEL_LABEL.get(channel, "")

        # 群机器人 Webhook 只回 errcode，不返回消息 ID；空着就别写「ID：」留个空尾巴
        if result.get("platform_msg_id"):
            note = f"平台消息 ID：{result['platform_msg_id']}"
        else:
            note = "发送成功（该通道不返回消息 ID）"
        if label:
            note += f"，通道：{label}"

        updated = store.transition(message_id, "replied", note)
        # 单独记一条出站消息：会话线程里「我说的话」靠它渲染，
        # 入站消息的状态机不受影响，未读/待处理统计也不会被自己发的话污染。
        _record_outbound(message, text, channel, result.get("platform_msg_id", ""))
        _emit("send", "ok", message_id, f"平台已受理（{label or '默认通道'}）")
        bus.publish({
            "type": "sent",
            "message_id": message_id,
            "platform_msg_id": result["platform_msg_id"],
            "text": text,
            "at": now_iso(),
        })
        return {"result": "replied", "message": updated,
                "platform_msg_id": result["platform_msg_id"], "channel": channel}

    # 重试耗尽，转死信等人工补发。
    # 这里不能从 replying 直接跳到 dead —— 状态机只允许 replying→send_failed→dead，
    # 少了中间那一步会直接抛 IllegalTransition，消息永远卡在「回复中」。
    _emit("send", "fail", message_id, result["error"])
    store.transition(message_id, "send_failed", f"发送失败：{result['error']}")
    updated = store.transition(message_id, "dead", "重试次数耗尽，转人工补发")
    return {"result": "dead", "message": updated, "error": result["error"]}


def _send_with_retry(adapter, message: dict, text: str, simulate_failure: bool, simulate_dead: bool = False) -> dict:
    """指数退避重试。对应 NFR-01：最多 5 次，间隔 0.5s 起逐次翻倍。

    simulate_dead 优先级最高：不调平台，每次直接失败，用来演示重试打满后的死信。
    """
    last_error = ""
    for attempt in range(1, config.RETRY_MAX_TIMES + 1):
        if simulate_dead:
            last_error = "模拟平台持续不可用（503）"
            if attempt < config.RETRY_MAX_TIMES:
                delay = config.RETRY_BASE_DELAY * (2 ** (attempt - 1))
                store.log_note(message["id"], "send_retry", f"第 {attempt} 次失败：{last_error}，{delay:.1f}s 后重试")
                _emit("send", "retry", message["id"], f"第 {attempt} 次失败：{last_error}，{delay:.1f}s 后重试")
                time.sleep(delay)
            continue

        if simulate_failure and attempt < 3:
            # 注入故障用：前两次故意失败，第三次成功，演示重试链路
            last_error = "模拟限流 429"
            store.log_note(message["id"], "send_retry", f"第 {attempt} 次失败：{last_error}，退避后重试")
            _emit("send", "retry", message["id"], f"第 {attempt} 次失败：{last_error}，退避后重试")
            time.sleep(config.RETRY_BASE_DELAY * (2 ** (attempt - 1)))
            continue

        result = adapter.send(
            conversation_id=message["conversation"]["id"],
            msg_type="text",
            content={"text": text},
            context=message.get("reply_context") or {},
        )
        if result["ok"]:
            return result

        last_error = result["error"]
        if attempt < config.RETRY_MAX_TIMES:
            delay = config.RETRY_BASE_DELAY * (2 ** (attempt - 1))
            store.log_note(message["id"], "send_retry", f"第 {attempt} 次失败：{last_error}，{delay:.1f}s 后重试")
            _emit("send", "retry", message["id"], f"第 {attempt} 次失败：{last_error}，{delay:.1f}s 后重试")
            time.sleep(delay)

    return {"ok": False, "platform_msg_id": "", "error": last_error or "重试次数耗尽"}


def confirm(message_id: str) -> dict:
    """模拟平台回执回来，闭环走到最后一格。"""
    updated = store.transition(message_id, "confirmed", "平台回执已确认")
    _emit("receipt", "ok", message_id, "回执到达")
    bus.publish({"type": "confirmed", "message_id": message_id, "at": now_iso()})
    return updated


# ------------------------------------------------------------------ 会话（微信式收件箱）

def _record_outbound(message: dict, text: str, channel: str, platform_msg_id: str) -> None:
    """把一条发出去的话记进 replies 表。

    落库失败只吞掉：平台那边已经收下了，这里只是留痕，
    不该因为本地一条 INSERT 失败就给用户回一个「发送失败」。
    """
    try:
        store.insert_reply({
            "id": schema.new_id(),
            "message_id": message.get("id"),
            "platform": message["platform"],
            "conversation_id": message["conversation"]["id"],
            "conversation_name": message["conversation"].get("name", ""),
            "text": text,
            "channel": channel,
            "platform_msg_id": platform_msg_id,
            "created_at": now_iso(),
        })
    except Exception:
        pass
    bus.publish({
        "type": "reply",
        "message_id": message.get("id", ""),
        "platform": message["platform"],
        "conversation_id": message["conversation"]["id"],
        "at": now_iso(),
    })


def list_conversations(platform: str | None = None, limit: int = 200) -> list[dict]:
    """会话列表：一个联系人（或一个群）一条，按最后一条消息倒序。

    微信的会话列表就是这个结构，左侧看到的是人和最后一句，不是一条条孤立的消息。
    """
    items = []
    for row in store.list_conversations(platform=platform, limit=limit):
        last = row["last_message"]
        last_reply = row["last_reply"]
        senders = row["senders"] or []

        conv_name = (last["conversation"].get("name") if last else "") or row["conversation_id"]
        first = senders[0] if senders else None
        # 单聊还是群聊，优先用适配器从平台事件解析出的权威会话类型；
        # 老数据或解析缺失时，再退回按「会话 ID/名 是否等于发信人」启发式判断。
        explicit_type = (last or {}).get("conversation", {}).get("chat_type")
        if explicit_type == "group":
            is_group = True
        elif explicit_type == "direct":
            is_group = False
        else:
            # 不能只看「目前有几个人说过话」：群里只有一个人发言时会被误判成单聊，
            # 等他同事一开口，会话名就从人名跳成群名。
            # 这里按会话本身的特征判断：
            #   企微应用 / 钉钉单聊里，会话 ID 或者会话名本身就等于对方；
            #   群会话两者都对不上（群名是「运维值班」这种）。
            is_direct = bool(first) and (
                row["conversation_id"] == first["id"] or conv_name == first["name"]
            )
            is_group = not is_direct

        # 单聊直接用人名，群聊用群名
        name = first["name"] if (not is_group and first) else conv_name

        preview_from, preview, preview_at, preview_kind = "", "还没有消息", row["last_at"] or "", "in"
        if last:
            decorate_message(last)
            preview_from = last["sender"]["name"]
            preview = last["summary"]
            preview_at = last["created_at"]
        if last_reply and last_reply["created_at"] >= preview_at:
            preview_from = "我"
            preview = last_reply["text"].replace("\n", " ")
            preview_at = last_reply["created_at"]
            preview_kind = "out"

        items.append({
            "key": f'{row["platform"]}:{row["conversation_id"]}',
            "platform": row["platform"],
            "platform_label": config.PLATFORM_LABEL.get(row["platform"], row["platform"]),
            "platform_color": config.PLATFORM_COLOR.get(row["platform"], "#888"),
            "conversation_id": row["conversation_id"],
            "name": name,
            "is_group": is_group,
            "members": [s["name"] for s in senders],
            "member_count": len(senders),
            "total": row["total"],
            "unread": row["unread"],
            "pending": row["pending"],
            "last_at": row["last_at"],
            "preview": preview[:60],
            "preview_from": preview_from,
            "preview_kind": preview_kind,
            "last_message": last,
        })

    # 补上「只有我方出站、还没有入站」的会话：主动发起的私聊在收件箱也要可见
    existing = {it["key"] for it in items}
    for row in store.list_outbound_conversations(platform=platform, limit=limit):
        key = f'{row["platform"]}:{row["conversation_id"]}'
        if key in existing:
            continue
        last_reply = row["last_reply"]
        preview = (last_reply["text"] if last_reply else "").replace("\n", " ")
        items.append({
            "key": key,
            "platform": row["platform"],
            "platform_label": config.PLATFORM_LABEL.get(row["platform"], row["platform"]),
            "platform_color": config.PLATFORM_COLOR.get(row["platform"], "#888"),
            "conversation_id": row["conversation_id"],
            "name": row["conversation_name"] or row["conversation_id"],
            "is_group": False,
            "members": [],
            "member_count": 0,
            "total": row["total"],
            "unread": 0,
            "pending": 0,
            "last_at": row["last_at"],
            "preview": preview[:60],
            "preview_from": "我",
            "preview_kind": "out",
            "last_message": None,
        })

    items.sort(key=lambda i: i["last_at"] or "", reverse=True)
    return items


def conversation_thread(platform: str, conversation_id: str, limit: int = 200) -> dict:
    """一个会话的完整对话：收到的和发出去的按时间排在一起。

    返回的 events 里 kind=in 是对方说的话、kind=out 是我方发出去的，
    前端按这个直接画左右气泡。
    """
    meta = next(
        (c for c in list_conversations(platform=platform, limit=500)
         if c["conversation_id"] == conversation_id),
        None,
    )
    if meta is None:
        raise KeyError(f"会话 {conversation_id} 不存在")

    messages = store.list_messages(
        platform=platform, conversation_id=conversation_id, limit=limit, ascending=True,
    )
    replies = store.list_replies(platform, conversation_id, limit=limit)

    answered = {}
    for reply in replies:
        if reply["message_id"]:
            answered[reply["message_id"]] = answered.get(reply["message_id"], 0) + 1

    events = []
    for m in messages:
        decorate_message(m)
        events.append({
            "kind": "in",
            "at": m["created_at"],
            "message": m,
            "reply_count": answered.get(m["id"], 0),
        })
    for r in replies:
        events.append({"kind": "out", "at": r["created_at"], "reply": r})

    # 同一秒里先收到再发出：入站排在前面，顺序才符合直觉
    events.sort(key=lambda e: (e["at"], 0 if e["kind"] == "in" else 1))
    return {"conversation": meta, "events": events}


def mark_conversation_read(platform: str, conversation_id: str) -> dict:
    """打开会话就相当于点开了聊天窗口，未读的推进到已展示。"""
    pending = [
        m for m in store.list_messages(platform=platform, conversation_id=conversation_id, limit=200)
        if m["status"] in ("received", "stored")
    ]
    changed = []
    for message in pending:
        try:
            store.transition(message["id"], "displayed", "打开会话，视为已展示")
            changed.append(message["id"])
        except Exception:
            continue
    if changed:
        bus.publish({
            "type": "read",
            "platform": platform,
            "conversation_id": conversation_id,
            "ids": changed,
            "at": now_iso(),
        })
    return {"count": len(changed), "ids": changed}


def send_followup(platform: str, conversation_id: str, text: str) -> dict:
    """在一个已有会话里主动再说一句（微信里随时可以接着聊）。

    这条不挂在任何入站消息上，所以不动状态机，只往 replies 记一笔。
    原路返回的凭证沿用这个会话里最近一条带凭证的消息：
    企微是 FromUserName，钉钉是 sessionWebhook（过期会自动降级到单聊）。
    """
    adapter = _require_adapter(platform)
    history = store.list_messages(platform=platform, conversation_id=conversation_id, limit=20)
    if not history:
        raise KeyError(f"会话 {conversation_id} 不存在")

    base = next((m for m in history if m.get("reply_context")), history[0])
    pseudo = {
        "id": base["id"],
        "platform": platform,
        "conversation": {"id": conversation_id, "name": base["conversation"].get("name", "")},
        "reply_context": base.get("reply_context") or {},
    }

    _emit("send", "start", base["id"], f"继续对话：发往{config.PLATFORM_LABEL.get(platform, platform)}")
    result = _send_with_retry(adapter, pseudo, text, False, False)
    if not result["ok"]:
        _emit("send", "fail", base["id"], result.get("error", "发送失败"))
        return {"result": "failed", "error": result.get("error") or "发送失败"}

    _record_outbound(pseudo, text, result.get("channel", ""), result.get("platform_msg_id", ""))
    label = CHANNEL_LABEL.get(result.get("channel", ""), "")
    _emit("send", "ok", base["id"], f"平台已受理（{label or '默认通道'}）")
    return {
        "result": "replied",
        "channel": result.get("channel", ""),
        "platform_msg_id": result.get("platform_msg_id", ""),
    }


def start_direct(platform: str, receiver_id: str, receiver_name: str, text: str) -> dict:
    """主动给某位通讯录成员发起一条私聊，不依赖已有入站会话。

    和 followup 的区别：followup 必须在一个已有会话里接着说；这里收件人可能从没
    发来过消息，直接按他的平台标识（飞书 open_id / 钉钉 staffId / 企微 userid）发出去，
    出站留痕进 replies 表，会话列表随后能看到这个纯出站会话。
    """
    adapter = _require_adapter(platform)
    receiver_id = (receiver_id or "").strip()
    text = (text or "").strip()
    if not receiver_id:
        raise ReceiveError("verify", "缺少收件人标识（open_id / staffId / userid）")
    if not text:
        raise ReceiveError("verify", "消息内容不能为空")

    conversation = {
        "id": receiver_id,
        "name": (receiver_name or "").strip() or receiver_id,
        "chat_type": "direct",
    }
    pseudo = {
        "id": "",
        "platform": platform,
        "conversation": conversation,
        # 飞书按 open_id 定向；钉钉/企微的 from_user 就是收件人标识
        "reply_context": {"from_user": receiver_id, "receiver_type": "open_id"},
    }

    _emit("send", "start", "", f"主动私聊发往{config.PLATFORM_LABEL.get(platform, platform)}")
    result = _send_with_retry(adapter, pseudo, text, False, False)
    if not result["ok"]:
        _emit("send", "fail", "", result.get("error", "发送失败"))
        return {"result": "failed", "error": result["error"] or "发送失败",
                "channel": result.get("channel", "")}

    channel = result.get("channel", "")
    _record_outbound(pseudo, text, channel, result.get("platform_msg_id", ""))
    label = CHANNEL_LABEL.get(channel, "")
    _emit("send", "ok", "", f"平台已受理（{label or '默认通道'}）")
    bus.publish({
        "type": "reply", "message_id": "", "platform": platform,
        "conversation_id": receiver_id, "at": now_iso(),
    })
    return {
        "result": "replied",
        "channel": channel,
        "platform_msg_id": result.get("platform_msg_id", ""),
        "conversation": conversation,
    }


def send_in_conversation(platform: str, conversation_id: str, text: str,
                         message_id: str | None = None,
                         simulate_failure: bool = False,
                         simulate_dead: bool = False) -> dict:
    """聊天窗口的发送入口：能挂到某条未回的消息上就挂，挂不上就当继续对话。

    为什么不一律走 followup：入站消息的状态机（已展示 → 已处理 → 回复中 → 已发送）
    是这道题的核心闭环，正常回复必须把它走完，只有「已经回过了、还想再说一句」
    才走纯出站的 followup。
    """
    target = None
    if message_id:
        message = store.get_message(message_id)
        if (message and message["platform"] == platform
                and message["conversation"]["id"] == conversation_id
                and message["status"] in REPLYABLE_STATUS):
            target = message

    if target is None:
        for message in store.list_messages(
                platform=platform, conversation_id=conversation_id, limit=50):
            if message["status"] in REPLYABLE_STATUS:
                target = message
                break

    if target is not None:
        return {"mode": "reply", **reply(target["id"], text, simulate_failure, simulate_dead)}

    return {"mode": "followup", **send_followup(platform, conversation_id, text)}


# ------------------------------------------------------------------ 演示辅助

def seed_demo(count: int = 5) -> list[dict]:
    """一次性灌几条历史消息，省得一打开页面是空的。

    每三条里掺一条待办，这样待办面板一进去就有东西可看，
    不用先手动点一遍「模拟待办」。
    """
    platforms = list(ADAPTERS)
    created = []
    for i in range(count):
        platform = platforms[i % len(platforms)]
        payload = mock_feed.make_todo_event(platform) if i % 3 == 2 else mock_feed.make_event(platform)
        # 这里的 payload 是进程内造的演示数据，没有平台签名；一旦 .env 里配了真实的
        # 企业微信 Token，verify() 会按官方规则真算签名并拒绝，所以必须标 trusted。
        result = receive(platform, payload, {}, preparsed=True, trusted=True)
        if result["result"] == "accepted":
            created.append(result["message_id"])
    return created


# ------------------------------------------------------------------ 待办聚合

def list_todos(platform: str | None = None, state: str | None = None, limit: int = 100) -> list[dict]:
    """跨平台待办清单。展示字段和消息列表保持一致，前端少写一套渲染。"""
    today = time.strftime("%Y-%m-%d")
    todos = store.list_todos(platform=platform, state=state, limit=limit)
    for todo in todos:
        todo["platform_label"] = config.PLATFORM_LABEL.get(todo["platform"], todo["platform"])
        todo["platform_color"] = config.PLATFORM_COLOR.get(todo["platform"], "#888")
        todo["state_label"] = "已完成" if todo["state"] == "done" else "未完成"
        # 只有没做完的待办才谈得上逾期
        todo["overdue"] = bool(todo["due_at"]) and todo["state"] == "open" and todo["due_at"] < today
    return todos


def complete_todo(todo_id: str) -> dict:
    """勾掉一条待办。重复勾选不算错，前端多点两次也不该报红。"""
    return store.complete_todo(todo_id)


def create_mock_todo(platform: str, title: str | None = None) -> dict:
    """演示用：造一条待办消息，走完整接收链路，落进待办清单。"""
    _require_adapter(platform)
    payload = mock_feed.make_todo_event(platform, title=title)
    # 同 receive_mock：事件是本进程造的，没有平台签名，配了真实 Token 时必须标 trusted。
    return receive(platform, payload, {}, preparsed=True, trusted=True)


def state_snapshot() -> dict:
    return {
        "mode": config.MODE,
        "stats": store.stats(),
        "todos": store.todo_stats(),
        "platforms": [
            {"name": name, "label": config.PLATFORM_LABEL[name], "color": config.PLATFORM_COLOR[name], "ready": True}
            for name in ADAPTERS
        ],
        "status_flow": state_machine.describe(),
        "subscribers": bus.subscriber_count(),
    }

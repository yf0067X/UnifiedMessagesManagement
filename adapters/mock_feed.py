"""模拟平台事件源。

演示时没有真实企业账号，用它按节奏往系统里灌消息，让闭环能完整跑一遍。
真实接入后这个模块不参与，adapter 直接收平台回调就行。
"""

import random
import time
import uuid

from core.schema import make_message

# 演示用的对话和人物，做成三组，看起来像真的三个平台在同时推消息
_SCENES = {
    "feishu": {
        "conversations": [
            {"id": "oc_feishu_dev", "name": "产品研发组"},
            {"id": "oc_feishu_weekly", "name": "周会同步"},
        ],
        "senders": [
            {"id": "ou_zhang", "name": "张颖"},
            {"id": "ou_li", "name": "李工"},
        ],
        "texts": [
            "登录页的接口联调好了，你那边什么时候能用？",
            "这版设计稿我改了三处，主要动了消息卡片的间距。",
            "初赛文档我这周五写完，需要谁帮忙看一下格式？",
            "飞书的回调地址已经配好，测试环境能收到事件了。",
            "明天上午十点评审，材料发群里了。",
        ],
    },
    "dingtalk": {
        "conversations": [
            {"id": "cid_ding_ops", "name": "运维值班"},
            {"id": "cid_ding_test", "name": "测试反馈"},
        ],
        "senders": [
            {"id": "dt_wang", "name": "王磊"},
            {"id": "dt_chen", "name": "陈晨"},
        ],
        "texts": [
            "线上那条告警我处理了，是 token 过期导致的。",
            "压测结果出来了，50 并发下 P95 大概 1.2 秒。",
            "钉钉这边的审批流要单独申请权限，得等两天。",
            "文件我传到共享盘了，路径发你钉钉。",
            "这个月的迭代计划更新了，注意查收。",
        ],
    },
    "wecom": {
        "conversations": [
            {"id": "wr_customer_a", "name": "客户对接群"},
            {"id": "wr_hr", "name": "入职答疑"},
        ],
        "senders": [
            {"id": "wm_liu", "name": "刘洋"},
            {"id": "wm_zhao", "name": "赵敏"},
        ],
        "texts": [
            "客户那边把验收时间提到周四了，我们得提前准备。",
            "企业微信的通讯录同步脚本我跑通了，明天能上线。",
            "请假单记得在新系统里补一下，纸质的不收了。",
            "合同盖章版已发你企业微信，麻烦查收。",
            "这周的客户回访记录我整理在表格里了。",
        ],
    },
}


def _pick_thread(platform: str) -> tuple[dict, dict]:
    """随机挑一个「会话 + 发信人」组合。

    一半概率走单聊：会话 ID 和名字就用这个人，界面上就是一个联系人一条会话，
    和真实企微/钉钉单聊的结构一致；另一半走群聊，群里再随机谁说话。
    以前是会话、发信人各自独立随机，会出现「赵敏在刘洋的单聊里发言」这种错位。
    """
    scene = _SCENES[platform]
    if random.random() < 0.5:
        sender = random.choice(scene["senders"])
        return {"id": sender["id"], "name": sender["name"]}, sender
    return random.choice(scene["conversations"]), random.choice(scene["senders"])


def make_event(platform: str, repeat: bool = False,
               sender_name: str | None = None, text: str | None = None) -> dict:
    """生成一条标准消息。

    repeat=True 时复用上一条事件的 event_id 之外的部分，用来演示幂等去重：
    系统会认出这是重复事件，直接丢弃，不会产生第二条消息。

    指定 sender_name 时按「这个人的单聊」造事件：会话 ID 直接等于他本人，
    同一个人再来第二条还会落进同一个会话，界面表现和真实单聊一致。
    这是为了演示「一个收件人同时收到很多人的消息」——
    手上只有一两个真号，靠这个入口能造出十几个联系人。
    """
    if sender_name:
        name = sender_name.strip()[:20]
        sender = {"id": f"mock_{name}", "name": name}
        return make_message(
            platform=platform,
            event_id=f"evt_{uuid.uuid4().hex[:16]}",
            conversation={**sender, "chat_type": "direct"},
            sender=sender,
            msg_type="text",
            content={"text": (text or "").strip() or "在吗？有空回我一下"},
        )

    conversation, sender = _pick_thread(platform)
    text = random.choice(_SCENES[platform]["texts"])

    event_id = f"evt_{uuid.uuid4().hex[:16]}"

    content: dict = {"text": text}
    msg_type = "text"

    # 会话 ID 与发信人相同即单聊，否则群聊；和真实适配器解析口径保持一致
    chat_type = "direct" if conversation["id"] == sender["id"] else "group"
    conversation = {**conversation, "chat_type": chat_type}

    # 每五六条里插一条文件消息，界面上能看到两种类型都支持
    if random.random() < 0.18:
        msg_type = "file"
        content = {"file_name": random.choice(["需求分析v1.1.docx", "接口契约.xlsx", "压测报告.pdf"])}

    return make_message(
        platform=platform,
        event_id=event_id,
        conversation=conversation,
        sender=sender,
        msg_type=msg_type,
        content=content,
    )


def make_duplicate(platform: str, message: dict) -> dict:
    """造一条和已有消息 event_id 相同的事件，用来验证去重。"""
    dup = dict(message)
    dup["id"] = uuid.uuid4().hex
    dup["created_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    dup["updated_at"] = dup["created_at"]
    return dup


# 演示用的待办标题，和三个平台各自的业务语境对得上
_TODO_TITLES = {
    "feishu": [
        "把初赛提交包按清单过一遍",
        "评审前补齐接口契约文档",
        "确认周会时间改成周三还是周四",
    ],
    "dingtalk": [
        "跟进审批流权限申请进度",
        "值夜班时检查一遍告警规则",
        "把压测报告发到运维群",
    ],
    "wecom": [
        "把客户验收时间确认下来",
        "补齐新同事的企业微信权限",
        "回访上周提需求的三个客户",
    ],
}


def make_todo_event(platform: str, title: str | None = None, due_in_days: int | None = 2) -> dict:
    """生成一条待办消息（msg_type=todo），用于演示跨平台待办聚合。

    due_in_days 是相对今天的天数，None 表示没有截止时间。
    """
    conversation, sender = _pick_thread(platform)
    todo_title = title or random.choice(_TODO_TITLES[platform])

    due_at = ""
    if due_in_days is not None:
        due_at = time.strftime("%Y-%m-%d", time.localtime(time.time() + due_in_days * 86400))

    return make_message(
        platform=platform,
        event_id=f"todo_{uuid.uuid4().hex[:16]}",
        conversation=conversation,
        sender=sender,
        msg_type="todo",
        content={
            "title": todo_title,
            "detail": f"来自{conversation['name']}的待办，截止 {due_at or '未设置'}",
            "owner": sender["name"],
            "due_at": due_at,
        },
    )

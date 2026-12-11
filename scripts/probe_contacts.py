"""三平台通讯录可达性探针（只读，不改任何数据）。

层次 3 要求"能和各通道通讯录人员收发消息"。被动回复只要有对方发来的消息就行，
但主动按人发起需要拿到对方的平台标识（飞书 open_id / 钉钉 userid / 企微 userid）。
这个脚本用现有 .env 凭证去问三平台：通讯录到底读不读得到、读得到几个人。
跑法：python scripts/probe_contacts.py
"""

import json
import sys
import urllib.error
import urllib.request

sys.path.insert(0, ".")

from adapters.dingtalk import DingTalkAdapter  # noqa: E402
from adapters.feishu import FeishuAdapter  # noqa: E402
from adapters.wecom import WeComAdapter  # noqa: E402


def http(url, data=None, headers=None, method=None):
    """发一个请求，把状态码和正文前若干字打回来；异常也当结果返回，方便看错误码。"""
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")[:400]
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8", "replace")[:400]
    except Exception as err:  # 网络层问题也要看得见
        return "ERR", str(err)[:300]


def probe_feishu():
    print("\n=== 飞书 通讯录 ===")
    try:
        token = FeishuAdapter()._get_token()
    except Exception as err:
        print("取 token 失败：", err)
        return
    print("token 拿到：", bool(token))
    code, text = http(
        "https://open.feishu.cn/open-apis/contact/v3/users?page_size=20&department_id=0",
        headers={"Authorization": f"Bearer {token}"},
    )
    print(f"contact/v3/users -> {code} {text}")
    code, text = http(
        "https://open.feishu.cn/open-apis/im/v1/chats?page_size=20",
        headers={"Authorization": f"Bearer {token}"},
    )
    print(f"im/v1/chats（机器人在的群）-> {code} {text[:300]}")


def probe_dingtalk():
    print("\n=== 钉钉 通讯录 ===")
    try:
        token = DingTalkAdapter()._get_token()
    except Exception as err:
        print("取 token 失败：", err)
        return
    print("token 拿到：", bool(token))
    for path, payload in (
        ("/topapi/v2/department/listsub", {"dept_id": 1}),
        ("/topapi/v2/user/list", {"dept_id": 1, "cursor": 0, "size": 20}),
    ):
        code, text = http(
            f"https://oapi.dingtalk.com{path}?access_token={token}",
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        print(f"{path} -> {code} {text}")


def probe_wecom():
    print("\n=== 企业微信 通讯录 ===")
    try:
        token = WeComAdapter()._get_token()
    except Exception as err:
        print("取 token 失败：", err)
        return
    print("token 拿到：", bool(token))
    for path in ("/user/simplelist?department_id=1", "/department/simplelist"):
        sep = "&" if "?" in path else "?"
        code, text = http(f"https://qyapi.weixin.qq.com/cgi-bin{path}{sep}access_token={token}")
        print(f"{path} -> {code} {text}")


if __name__ == "__main__":
    probe_feishu()
    probe_dingtalk()
    probe_wecom()
# 平台账号申请与配置 Checklist

对应任务：PREP-02。覆盖飞书、钉钉、企业微信三平台，逐项记录账号类型、回调地址、权限范围与测试群/企业。密钥、Token、加签密钥均不写入本文件，统一放在服务器 `.env` / 环境变量，仓库只保留配置项名称。

## 通用约定

- 公网入口：`http://81.71.129.36/`，回环 `127.0.0.1:8000`，宿主机 Caddy 反代 80 端口。
- 三平台统一回调前缀：`/webhook/<platform>`，分别为 `/webhook/feishu`、`/webhook/dingtalk`、`/webhook/wecom`。
- 服务器出口 / 可信 IP：`81.71.129.36`（广州轻量实例）。
- 测试企业/团队：`统一消息管理`（飞书团队域名 `qcnp3aap7hu8.feishu.cn`）；测试群统一命名「多平台消息统一管理」。

## 一、飞书（自建应用机器人）

| 项 | 内容 |
|---|---|
| 应用类型 | 企业自建应用机器人 |
| App ID | `cli_ab9d43be15f85bf7`（Secret / Verification Token 见 `.env`，不入库） |
| 消息接收方式 | 事件订阅（Webhook 回调） |
| 回调地址 | `http://81.71.129.36/webhook/feishu`，已通过 `url_verification` 挑战校验 |
| 订阅事件 | `im.message.receive_v1`（接收消息 v2.0） |
| 已开通权限 | 获取与发送单聊、群组消息；以应用身份发消息；读取用户发给机器人的单聊消息；获取群组中其他机器人和用户 @当前机器人的消息 |
| 对外共享 | 已勾选「允许机器人被添加到外部群中使用」「允许外部用户与机器人单聊」；外部用户单聊审核策略保留默认「需审核」 |
| 认证状态 | 团队未做组织认证；已完成**个人实名认证**解锁对外共享 |
| 测试会话 | 内部群、外部群（成员含外部成员周林维）、机器人单聊 |

## 二、钉钉（企业内部应用机器人 + 群自定义机器人）

| 项 | 内容 |
|---|---|
| 企业内部应用 | 应用 AppKey / AppSecret 见 `.env`；消息接收方式为 **Stream 长连接**，无需公网回调 |
| Stream 开关 | `UMM_DINGTALK_STREAM=1`，后端启动即连钉钉网关，断线自动重连 |
| 群自定义机器人 Webhook | 出站 Webhook 地址（access_token 见 `.env`），安全设置为**加签**（SEC 开头密钥见 `.env`） |
| Outgoing 回调地址 | `http://81.71.129.36/webhook/dingtalk`（自定义机器人开启 Outgoing 后由钉钉把 @机器人 消息 POST 到此） |
| 验签 | 入站 header `timestamp` + `sign`，HmacSHA256(`timestamp+\n+secret`) → Base64；加签 SEC 优先、应用 Secret 兜底 |
| 出口 / 可信 IP | `81.71.129.36` |
| 测试会话 | 内部群（Stream 双向闭环）、自定义机器人所在群（Webhook 出站 + Outgoing 入站） |

## 三、企业微信（自建应用 + 群机器人 Webhook）

| 项 | 内容 |
|---|---|
| 应用类型 | 企业内部自建应用 |
| AgentId | `1000002`；内部 appid `5629500316814529`（Corp Secret / Token / EncodingAESKey 见 `.env`） |
| 回调地址 | `http://81.71.129.36/webhook/wecom`，已通过 echostr 校验 |
| 回调加密 | Token + EncodingAESKey；XML 报文，`msg_signature/timestamp/nonce` 在 URL 参数 |
| 可信 IP | 已包含 `81.71.129.36` |
| 群机器人 Webhook | 出站推群用（key 见 `.env`）；自建应用回调只收私聊、不收群聊 |
| 测试会话 | 自建应用单聊；群方向仅 Webhook 出站通知 |

## 申请与配置步骤复核

1. 新建企业/团队并创建自建应用，补齐机器人能力与上述权限范围。
2. 在开放平台「事件接收 / 消息接收」填入对应 `/webhook/<platform>` 地址，完成挑战校验。
3. 配置可信 IP / 出口 IP 为服务器公网地址。
4. 把应用机器人拉入测试群，确认群内 @机器人 或单聊能触发回调。
5. 凭证统一填入服务器 `.env`，本地与仓库不保留任何 Secret、Token、加签密钥明文。

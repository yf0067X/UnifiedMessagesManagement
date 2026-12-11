# 模拟答辩问答库（CL-04）

> 每个问题都给出**可直接说出口的答案**和**证据位置**。评委追问时先给结论，再指证据，不背长段落。
> 证据优先顺序：跑得起来的系统 > 仓库里的记录 > 口头解释。

## 一、架构与选型

**Q1：为什么不用 WebSocket 做实时推送？**
A：方向是单向的——所有写操作都是普通 POST，浏览器不需要通过长连接上传数据。用 SSE 一个生成器加订阅队列就够了，浏览器端 `EventSource` 自带重连，调试时 `curl -N /api/stream` 就能看见事件。WebSocket 要多引依赖、自己写心跳和重连，收益为零。
证据：`docs/design/adr/0003-sse-over-websocket.md`；`GET /api/stream` 现场可演示。

**Q2：单 worker 会不会撑不住？**
A：单 worker 是刻意的：SQLite 靠进程内锁保证写串行，多 worker 会跨进程写冲突。为了不让 SSE 长连接把唯一的 worker 占死，用 `gthread` 8 线程。压测时 2 条 SSE 长连接在线，普通接口响应 45~57ms。
证据：`docs/压测报告-NFR-05.md`；`docs/deployment.md` 第二节参数说明。

**Q3：三个平台差异这么大，代码怎么不被写乱？**
A：适配器层收口。入站统一进 `service.receive()`，出站统一走 `service.reply()`，平台差异只在 `adapters/feishu.py`、`adapters/dingtalk.py`、`adapters/wecom.py` 内部。同一套状态机、入库、去重、前端，换平台不换主流程。
证据：`docs/design/architecture.md`；`adapters/` 目录。

**Q4：为什么要幂等键是 `(platform, event_id)`？**
A：单列 `event_id` 唯一会撞号——不同平台的 event id 可能相同，先到的那条会把后到的判成重复丢掉。改成联合唯一，并在老库上自动迁移。
证据：`docs/design/adr/0002-idempotency-key-per-platform.md`；现场可重复推送同一条消息，返回 `{"result":"duplicate"}`。

## 二、平台能力与边界（最容易被追问）

**Q5：企业微信为什么只能私聊，群聊不行？**
A：自建应用的接收消息回调只覆盖应用会话（私聊），群消息不走这个回调；群机器人 Webhook 只能出站进群，收不到群里的消息；外部客户群双向收发没有官方接口。这不是没做，是平台没给能力。
证据：`docs/验收记录-功能测试.md` 第十九、二十一节；`docs/企业微信接入指南.md`。

**Q6：个人微信为什么不接？**
A：没有官方开放接口，能接的只有外挂/协议逆向，属于违规且不稳定，明确不做。范围里只写企微。
证据：`docs/submissions/final-design.md` 第 1 节范围说明。

**Q7：钉钉为什么不用 HTTP 回调？**
A：官方要求消息接收地址是公网 HTTPS；我们当前只有 :80 的 HTTP 反代，没有备案域名和证书。而且钉钉两种接收模式互斥，切过去地址不通就是入站全断。所以入站走 Stream 长连接，HTTP 回调那条路代码留着了（`/webhook/dingtalk` 和双密钥验签都在），只是没配到平台侧。
证据：`docs/design/adr/0004-dingtalk-inbound-stream.md`；`/healthz` 里 `dingtalk_stream.running=true`。

**Q8：钉钉回复一小时后就失效，怎么办？**
A：`sessionWebhook` 约一小时有效，所以回复做成三级降级：原会话 sessionWebhook → 机器人单聊 → 群机器人 Webhook。过期自动降级，流水线里标注走了哪条通道。
证据：`docs/钉钉接入指南.md` 第 10 节「回复怎么回到原会话」。

**Q9：飞书外部群怎么做到的？**
A：自建应用做了个人实名认证并开启对外共享发版（1.0.3），把机器人拉进外部群，外部成员周林维在群里，双向收发实测通过。
证据：`docs/验收记录-功能测试.md` 第二十二节；`docs/accounts/checklist.md`。

## 三、状态机与数据

**Q10：状态能被随便改吗？**
A：不能。状态流转由 `config.STATUS_FLOW` 定义，非法跳转直接拒绝；终态消息前端禁用回复入口；已回复的消息再次回复返回 409。
证据：`docs/design/state-machine.md`；`tests/test_state_machine.py`。

**Q11：平台回调重复推同一条消息会重复入库吗？**
A：不会，幂等键拦截，第二次返回 duplicate。
证据：现场可演示 `/api/mock/duplicate`。

**Q12：数据丢了怎么办？**
A：SQLite 支持在线备份，`sqlite3 data/umm.db ".backup ..."` 配合定时任务；回滚流程写在部署文档里，包括代码、数据、配置三类回滚和不可回滚项。
证据：`docs/deployment.md` 第五、六节。

## 四、部署与可复现（有硬证据的地方）

**Q13：怎么证明这东西换台机器也能跑起来？**
A：做了两次独立环境从零部署：Ubuntu 22.04 + Python 3.12.11 一台，Ubuntu 24.04 + Python 3.12.3 一台，各自独立目录、独立 venv、独立空库、独立端口。两次都走完建 venv、装依赖、全量单测、起 gunicorn、健康检查、登录、收发、重启持久化。
证据：`docs/deployment.md` 第七节，里面有提交号、包 SHA-256、每步时间点和输出摘录。

**Q14：这两次演练是不是一次成功、一路绿灯？**
A：（这题要正面回答，别装）不是，暴露了三个问题，都写了处理：
1. 两个飞书单测在干净环境下失败——它们依赖运行目录里有没有 `.env`；修法是用例自己把 `MODE` 钉成 `real`。
2. 服务器没有 `python3-venv`，`python3 -m venv` 直接报错；补装后通过，并把这条前置写进文档。
3. 重启时误杀了 worker 而不是 master，端口被占导致新进程起不来；按 master 停、等端口释放的顺序重启才干净。
证据：`docs/deployment.md` 第七节「失败记录」，失败日志原样保留，没删。

**Q15：容器化跑通了吗？**
A：镜像文件和 compose 配置都在，静态审查、依赖闭合、Linux 依赖层等价验证都做了；但 `docker build` 在当前环境拿不到 mount/unshare 权限，没跑成真实构建。这条如实标为未实测，不吹。
证据：`docs/deployment.md` 第三节。

## 五、安全

**Q16：回调被人伪造怎么办？**
A：每个平台都验签：飞书校验 verification token 并做常数时间比较；钉钉按 `timestamp + "\n" + secret` 做 HmacSHA256，兼容量群机器人加签 SEC 和自建应用 appSecret，并卡一小时时间偏差防重放；企微校验 Token 与 EncodingAESKey。mock 模式默认拒绝未签名回调。
证据：`tests/test_adapters.py`（正确签名放行、篡改拒绝、过期拒绝）；现场空包 POST 返回 400。

**Q17：密钥怎么管的？**
A：只放 `.env`，`.gitignore` 排除，不进仓库、不进日志、不进截图；代码里读 `config.py`，仓库里只留 `.env.example` 的空模板。
证据：`.gitignore`；`.env.example`。

**Q18：内网直连有没有越权风险？**
A：应用只监听 `127.0.0.1:8000`，由宿主机反代对外；网页登录用会话签名密钥（`UMM_SECRET_KEY`）保护，多实例必须同值。管理接口没有做角色分级，这是已知局限，赛题场景是单人使用。
证据：`docker-compose.yml` 端口绑定；`config.py`。

## 六、压力与被问穿时的兜底

**Q19：并发量测过吗？**
A：NFR-05 做过压测并留了报告，指标在 `docs/压测报告-NFR-05.md`。说明这是单机 SQLite 的演示级实现，不是高并发架构，量级上限讲清楚，不夸大。

**Q20：如果现场网络断了怎么办？**
A：兜底有两条：本地 `python app.py` 直接起 mock 模式，不需要任何平台凭证就能完整演示入库、状态流转、回复 UI；另外真实链路的历史证据都在仓库文档里，可以拿文档讲。
证据：`docs/deployment.md` 第一节；`UMM_MODE=mock`。

**Q21：AI 能力在哪？**
A：定位是可选增强，主闭环无 AI 也完整。摘要/分类/草稿这些挂在服务层旁路，失败就降级为不附加结论，不阻塞入库和人工回复。当前没有接具体模型，接口位预留了。
证据：`docs/submissions/final-design.md` 第 9 节。

**Q22：这套东西和直接用飞书多端有啥区别？**
A：飞书只能管飞书。这里是把三个平台的消息放进一个收件箱，统一状态机和统一回复入口，跨平台的待办也在一个抽屉里。价值在"统一"和"可追溯"，不在替代某个客户端。

## 答辩前自检

- 能在一分钟内把架构图画出来（接入层 / 适配器 / 核心服务 / 存储 / 前端）。
- 能说清三个平台各自的入站方式：飞书 HTTP 回调、钉钉 Stream、企微 HTTP 回调。
- 能解释每个"没做"的原因，且理由都是平台能力或合规，不是没时间。
- 被问到数字（166 单测、两次演练、压测指标）时，能立刻指到文件。
- 不主动提未实现的：文件消息发送、通讯录成员列表接口、AI 具体模型。
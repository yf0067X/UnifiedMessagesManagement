# Harness 进度与交接

> 本文件只记录导航信息。唯一任务状态见 `feature_list.json`；唯一验收结论见验证命令与 evidence。

## 当前交接（2026-12-11 12:50 · 28/33 通过；剩余全被 DP-02 人工演练锁住；钉钉 Outgoing 卡在公网 HTTPS 前置）

- **Harness 状态（已核验）**：`status` = **28/33**；门禁 G0=3/3、G1=4/4、G2=6/6、G3=6/6、G4=5/5、G5=3/5、G6=1/4。`harness validate`、`harness ci`、`harness pre-commit` 均通过；本地全量 **166 单测全绿**。
- **本轮本地归档（未 push）**：verify 产生的证据与状态指针已提交 `8dd5483`，架构文档措辞补充已提交 `077ab40`；工作区干净。未提交 `.env`/日志/数据库；未执行 push。
- **剩余 5 项解锁链（机器侧无可再解锁项）**：
  - `DP-02`（人工，Must）：两次独立干净 Linux 环境从零部署演练，命令/日志/健康检查/时间记录完整，失败记录不删。当前唯一 Linux 是生产云主机，本地为 Windows，不满足「两次独立干净环境」；不可在同一台主机重复 venv 注水通过。
  - `DP-03`（文档，被 DP-02 阻塞）：部署指南 `docs/deployment.md` 已含命令/故障排查/回滚，待上游解锁后 verify。
  - `CL-02`（人工录 5~8 分钟闭环演示视频，ready=false，被 DP-02 阻塞）；`CL-03`（决赛文档 `docs/submissions/final-design.md` 已就绪，被 DP-03 阻塞）；`CL-04`（人工模拟答辩 + 兜底环境实测，ready=false，被 CL-02/CL-03 阻塞）。
- **服务器基线（只读复核）**：`81.71.129.36` `/healthz` `status=ok`、`mode=real`、钉钉 Stream `running=true`、`received_count=0`（近 12h 无人 @，链路在线）；`umm-app` Up healthy；另两个无关容器 `mianmianmaster`/`mianmian-backend` 勿动。公网 POST 三平台 `/webhook/*` 空包均 400，路由可达、验签/解析拦截生效。
- **钉钉 Outgoing 现状**：
  - 后端就绪：`POST /webhook/dingtalk` 复用统一入口；验签兼容群机器人加签 SEC 与自建应用 appSecret（`timestamp\nsecret`，HmacSHA256→Base64，卡 1h 时间偏差）；`parse` 兼容 `atUsers` 兜底工号；出站三级降级（sessionWebhook → 机器人单聊 → 群 Webhook）。
  - 平台侧未配，两个前置卡点：① 开放后台 `open-dev.dingtalk.com` 需本人钉钉扫码登录，内置浏览器无会话；② 官方要求消息接收地址为**公网可访问的 HTTPS 服务**，当前服务器仅 `:80` HTTP 裸 IP `81.71.129.36`，无备案域名、无 TLS 证书、无 nginx（已核：无 letsencrypt 证书、Caddy 仅反代 :80）。
  - 风险提示：若把机器人从 Stream 切到 HTTP 模式，Stream 会停；HTTPS 地址不通时钉钉入站会中断，不能在未解决地址前贸然切换。
- **Outgoing 可选路径（待用户拍板）**：
  - A. 维持现状：钉钉入站走 Stream 长连接，内部群双向 + 单聊已闭环，已满足赛题层次 2/3 验证；HTTP Outgoing 作为备选链路保留。
  - B. 提供已备案域名并解析到 `81.71.129.36`：我补 Caddy/443 自动证书反代，再在后台切 HTTP 回调并回测。
  - C. 接受临时穿透域名（cpolar/ngrok 类）：可立即拿到临时 HTTPS 域名，但免费版域名随机轮换、稳定性有限，仅适合演示回测。
- **仍待人工/外部触发**：飞书外部成员单聊待对方周林维发起并过审；演示视频、模拟答辩需本人录制/复核。
- **遗留技术缺口（非阻塞）**：网络超时/平台 429 响应码适配器级故障注入用例待补；文件消息发送、通讯录成员列表接口未实现。

## 上一轮交接（2026-12-11 00:55 · 钉钉 Outgoing 代码已上线；待后台配回调地址并群内回测）

- **服务端基线（已核验）**：腾讯云 `81.71.129.36`，`/healthz` `status=ok`、`mode=real`、钉钉 Stream `running=true`；容器 `umm-app` Up healthy；生产库 `messages.chat_type` 补列迁移已生效。
- **飞书层次 2 外部群双向闭环已实测通过**：个人实名认证完成、版本 1.0.3 对外共享两项已开并审批上线；外部群「多平台消息统一管理」（yf + 周林维）已拉机器人；入站入库、`service.reply()` 完整状态机 replied、群内两条回复可见。明细见验收文档第二十二节。
- **钉钉 Outgoing 入站：代码 + 部署已完成**：`adapters/dingtalk.py` 入站验签按官方修正（`stringToSign=timestamp+"\n"+secret`，HmacSHA256→Base64），密钥 `webhook_secret`(SEC) 优先、`app_secret` 兜底；`parse` 兼容 `atUsers` 兜底工号；入站复用通用 `POST /webhook/dingtalk` → `service.receive()`。改动已同步服务器并 `docker compose up -d --build` 重启，容器内新代码已核对；Webhook 出站隔离自测 `ok=True/channel=webhook`。本地全量 **166 单测全绿**。
- **钉钉未完成（下一动作）**：在持有该自定义机器人的群后台开启 Outgoing，POST 地址填 `http://81.71.129.36/webhook/dingtalk`；群内 @自定义机器人，验证后端入库（`chat_type=group`）后从统一入口回复走 Webhook 回群，形成双向闭环证据。
- **未完成 / 待外部触发**：飞书层次 3 外部用户单聊——开关已开，首次单聊默认需所有者审核；我方无外部成员 `open_id`，待周林维在其飞书发起单聊、过审后再实测按人定向收发。
- **平台边界（不变）**：钉钉企业内部机器人仅内部群；企微机器人进不了外部客户群，外部客户群双向无官方 API；个人微信无官方接口不做。
- **代码侧已具备**：层次 2 入站归群 / 出站回群 / 前端群标识；层次 3 被动按人收发 + 主动发起私聊。本轮改动与测试明细见 `docs/验收记录-功能测试.md` 第二十三节。
- **遗留**：文件消息发送未实现；通讯录成员列表接口未做（主动发起需手填平台标识）。
- 更早交接：飞书外部群闭环见第二十二节；钉钉群聊闭环、飞书对外共享排查、三平台外部群能力对照见第二十一节；公网回调与三平台双向复测见第十九/二十节。

## 上一轮交接（2026-12-10 13:40 · 公网回调已配置，待真实收发复测）

- **服务器**：腾讯云轻量 `81.71.129.36`（实例 `lhins-6ygsx2jv`，广州，4C4G/40G），Ubuntu 24.04，Docker 29.1.3 + compose v2.40.3；SSH 免密 `ubuntu@81.71.129.36`（本机私钥 `~/.ssh/id_ed25519`，本机重启后 ssh 不在 PATH，须用完整路径 `C:\Windows\System32\OpenSSH\ssh.exe`/`scp.exe`）。
- **部署形态**：源码在服务器 `~/umm`；compose 服务 `app`/容器 `umm-app`，gunicorn `-k gthread -w 1 --threads 8`，卷 `./data:/app/data`，`restart: unless-stopped`；容器端口 `127.0.0.1:8000:8000`（只绑回环）。宿主机 Caddy（系统服务）监听 `*:80` 反代到 `127.0.0.1:8000`；Caddyfile 备份 `/etc/caddy/Caddyfile.bak.20261208`，模板见本地 `scripts/Caddyfile.deploy`。
- **服务端健康（已核验）**：公网 `http://81.71.129.36/healthz` 200，`mode=real`，`dingtalk_stream.running=true`；容器 Up healthy。容器内探活三平台 `_get_token()` 全部 `token_ok=True`（飞书 tenant_access_token、企微 access_token、钉钉 access_token 凭证均有效）。公网 POST `/webhook/feishu` 的 url_verification 正确回显 challenge。
- **后台回调（已保存、校验通过）**：
  1. 企微自建应用（AgentId 1000002，appid 5629500316814529）：API 接收消息 URL 已改为 `http://81.71.129.36/webhook/wecom`，保存后回汇总页，echostr 校验通过；Token / EncodingAESKey 未动。
  2. 飞书自建应用（App ID cli_ab9d43be15f85bf7）：事件配置「将事件发送至开发者服务器」，请求地址已改为 `http://81.71.129.36/webhook/feishu`，保存通过 url_verification；已订阅事件 `im.message.receive_v1`（接收消息 v2.0），权限已开通。回调配置 tab（卡片交互）保持默认长连接，未使用。
  3. 钉钉走 Stream 长连接出站，无需公网回调，已在线。
- **三平台双向复测已闭环（2026-12-10 21:45）**：三端各发一条「测试」均入库；飞书 `channel=app`、钉钉 `channel=session`、企微 `channel=app` 出站均 `result=replied`，用户在三端客户端确认收到回信。企微出站首遇 `60020`（可信 IP 白名单不含服务器出口），在后台「企业可信IP」追加 `81.71.129.36` 后成功。复测证据见 `docs/验收记录-功能测试.md` 第十九节；飞书/企微接入指南已同步公网现状。
- **遗留（非阻塞）**：企微那条入站消息因首次失败被置 `dead`，二次 followup 已送达但不回写原消息终态；文件消息发送未实现；群消息入站本轮未单独复测；公网 IP 直连无备案域名，后续若平台收紧需补域名 + 反代。
- **新需求规划（未开工）**：用户希望从应用/机器人身份扩展为「以本人身份接入、监测真人消息并真实回复」。能力边界与分阶段改造路线见 `docs/用户身份接入改造设计.md`；结论：出站真人身份飞书可行（OAuth + `im:message.send_as_user`）、钉钉部分可行待实测、企微受限；入站真人私聊无官方实时通道，只能合规历史拉取/会话存档；个人微信外挂不做。第一阶段建议先做飞书用户身份出站样板。
- **风险/注意**：企微后台提示回调需备案主体关联域名；本次公网 IP 直连保存已通过校验，但后续若平台收紧需评估自有域名 + 反代。境内服务器绑域名对外 Web 服务需 ICP 备案。旧临时隧道域名（tunnelmole/cpolar）均已失效，与本次公网链路无关。

## 上一轮交接（2026-12-08 19:33）

- 企微真实双向收发闭环已打通：后台回调 URL 已改为 `https://rtxqer-ip-163-125-126-86.tunnelmole.net/webhook/wecom` 并保存成功（echostr 校验 200）。
- 实测证据：入站 19:31:41 `event_id=7716894307571137627`（YaoFeng「测试」）隧道 POST 200 后入库；出站 19:32:52 会话级回复 `channel=app`，企微返回 msgid，成员会话内可见。
- 排查结论：群聊「群看板」消息不走应用回调，应用回调只收私聊应用会话；群机器人 Webhook 只负责出站进群。
- 回归：146 单测全绿，本轮未改业务代码。
- 仍受限：飞书接收 21001；钉钉群 @ 仅单聊证据；文件消息未实现；群消息入站（ChatId 群回调）未实测；隧道域名随重启轮换；NFR-05 压测、Docker 真机未做。

## 上一轮交接（2026-12-08 19:03）

- 本轮主题：**多联系人会话收件箱**（像微信一样一个收件人收很多人的消息）。首页从「一列消息平铺」改成三栏：
  左会话列表（未读/待回角标）、中聊天窗口（气泡 + 输入框）、右这条消息的闭环流水线。
  数据层新增 `replies` 表；`core/service.py` 新增 `list_conversations/conversation_thread/mark_conversation_read/send_followup/send_in_conversation`；
  `app.py` 新增 4 个会话接口；前端 `app.js` 重写、`index.html` 改三栏、`style.css` 加会话/气泡样式。
- 演示入口：右上「以同事身份发一条」（`POST /api/mock/push` 带 `sender`/`text`），同名落同一会话，用来造「很多人同时发消息」。
- 本轮修掉：右栏详情空白（flex 压缩 → 整列滚动）、群聊 1 人也显示人数、企微按人失败偷偷降级到群 Webhook、
  企微自检每次都新增一个「陌生人」会话（改成固定 `umm-selftest`，并把历史 4 条并成「回调自检」）、
  验收脚本「首屏数据」仍断言 `"messages"`。
- 实测基线：单测 **146 条**全绿；`verify_all.ps1` 全绿（端到端 75、安全 28、企微加密回调 3 步）；演示库未被验收脚本触碰。
- **企微回调地址本轮又轮换**：`https://rtxqer-ip-163-125-126-86.tunnelmole.net/webhook/wecom`
  （隧道 `/healthz` 公网可达，但**后台 URL 还没改**，真实入站暂时收不到，需要在企微后台保存一次）。
  可信 IP 白名单仍是 `27.38.126.200;163.125.126.86`（出口 IP 未变）。
- 真实库现状：8 个会话（`wecom:YaoFeng`、`wecom:回调自检`、`dingtalk:姚锋`、两个钉钉群、两个飞书群、一个企微群）。
- 真实发送复测：企微应用按人发 `channel=app` 两条（带 `from_user` 与仅靠 `conversation_id` 的兜底路径都通），平台 msgid 正常。
- 历史交接（2026-12-08 17:34，保留备查）：生产启动链路补齐（`create_app()` 里起线程、gunicorn gthread）；
  企微可信 IP 放行后 `channel=app` 复测通过；证据见 `docs/验收记录-功能测试.md` 第十二/十三节。

## 上一轮交接（2026-12-08 17:34）

- 当前分支：`main`（已把 `origin/main` 的 harness + demo 合入本地工作，合并提交 `691fe05`）。
- 代码位置：根目录（`app.py` / `core/` / `adapters/` / `web/` / `tests/`）是活跃实现；
  `demo/统一消息管理_初赛提交/` 只作为初赛提交快照保留，不再单独演进。
- **运行在真实模式（`UMM_MODE=real`）**：钉钉长连接在线（healthz `running=true`），飞书/钉钉/企微群机器人发送都是真实外呼。
  演示库已备份到 `data/backups/umm-before-reply-context-20261207.db`，`messages` 表自动加了 `reply_context` 列。
- **企微当前有效回调地址**：`https://dj1kvp-ip-163-125-126-86.tunnelmole.net/webhook/wecom`
  （隧道再重启域名又轮换；后台 URL 已于 17:31 更新保存成功，echostr 校验通过）。
  中继 + tunnelmole 隧道在跑，公网 `/healthz` 可达；`wecom_online.ps1 -Status` 可复查。
- **可信 IP 白名单**：现含 `27.38.126.200` 与新出口 `163.125.126.86`；新 IP 放行后应用发消息复测 `channel=app` 成功。
- **新隧道下真实闭环复测通过（17:34）**：桌面客户端发「测试」→ 公网回调解密入库 `fe352af3…`（sender `YaoFeng`，`reply_context` 按人落库）
  → 网页 `POST /api/messages/<id>/reply` 走应用 API 回复，`channel=app`、`result=replied`，平台 msgid 落库；
  轨迹 `received→stored→displayed→processed→replying→replied` 完整。证据见 `docs/验收记录-功能测试.md` 第十三节。
- **生产启动链路补齐（本轮）**：模拟推送滴答、钉钉长连接从 `__main__` 移入 `create_app()` 并加单次守卫，
  gunicorn 拉起时长连接自动启动；`Dockerfile` 与 `scripts/deploy_vps.sh` 都改装 `requirements-prod.txt`，
  用 `gunicorn -k gthread -w 1 --threads 8 --timeout 120 app:create_app()`。本地提交 `f84ba25`、`68c5b1c`。
- 历史改动（保留备查）：原路回复三级降级 + 企微按人回；未处理直接回复自动补两步、终态拒绝；终态消息前端禁用回复入口；
  `verify_all.ps1` 显式钉 mock 模式。详见验收记录第八/十/十一节。
- 实测基线：单测 130 条全绿；`verify_all.ps1` 全绿（端到端 75、安全 28、企微加密回调 3 步）；演示库未被验收脚本触碰。
- 唯一推荐下一动作：做 NFR-05 并发压测、在干净 Linux 实际构建运行 Docker 镜像；飞书接收需企业认证团队或 RPA 读客户端才能继续。
- 仍未完成：飞书接收（租户策略 21001，需企业认证）、钉钉群 @ 机器人（个人账号建不了群）、
  NFR-05 并发压测、Docker 镜像实测、文件消息发送。
- 风险：飞书接收在认证前不可用；钉钉 `sessionWebhook` 约一小时失效，长期运行只能降级单聊；
  家庭宽带出口 IP 可能变动，再遇 `60020` 需以报错里的新 `from ip` 回填可信 IP；免费隧道域名随重启轮换，生产需固定子域名或公网服务器。
- 禁止：把本轮代码改动表述为 G3/G4 门禁通过。
- 前两批改动（保留备查）：
  1. 审查报告整改：mock 接口参数错误 500→400、模拟模式未签名回调默认 403、
     解析失败队列上限、飞书验签常量时间比较、异常文案脱敏、
     飞书/钉钉 token 失效即时刷新重发（NFR-02 后半）。
  2. 功能与契约：跨平台待办聚合（todos 表 + 3 个接口 + 右侧抽屉/徽标/SSE 联动）；
     幂等键由 `event_id` 单列唯一改为 `(platform, event_id)` 并带老库自动迁移（ADR 0002）；
     DS-01~DS-05 交付；`docs/deployment.md` 干净 Linux 演练记录。
- 流程账仍未动：任务状态 0/33，`PREP-01` / `PREP-02` 仍需真人以真实姓名批准后才能按依赖逐个 `verify`；
  在这之前直接 `verify IM-*` 一定失败，不是代码问题。
- 部署侧风险：本机与云主机都没有可用的 Docker 构建环境，`DP-01/DP-02` 仍无法实测；
  NFR-08 第二次部署演练（换环境复跑）未做。
- 禁止：把本轮代码改动表述为 G3/G4 门禁通过。

## 历史摘要

### 2026-11-18 · Demo 全面审查

- 审查报告见 `docs/review/demo-review-2026-11-18.md`；结论是 demo 质量合格但游离于 harness 之外，
  另列 18 项问题（2 处 500、模拟模式回调开口、NFR-02 后半缺失等）。本轮已修其中 5 项。

### 2026-11-13 · Harness bootstrap

- 新增仓库内角色、任务、门禁、报告 Schema、DSH 适配和本地/CI 验证入口。
- 原 `docs/index.md` 保留为管理基线；执行日期以 `execution-plan.json` 为准。
- 修正原依赖中 IM-03 → IM-04 的非必要串行；两者在核心与账号条件满足后可并行。
- 原 Phase 5 重复任务编号 `IM-07*` 规范为 `ENH-01`。
- 加入独立任务/门禁证据、SHA-256 指针、Git 历史状态锚点与 CODEOWNERS 外部信任边界。

## 会话结束检查单

1. 工作区只包含本任务相关改动，失败证据未删除。
2. 已运行必要验证，命令与退出码已写入报告。
3. 若任务通过，必须能看到对应 `last_verification`；否则不得声称完成。
4. 更新本文件的“当前交接”，写清唯一下一动作与阻塞。
5. 提交 Git；提交哈希写入会话交接模板或 Agent 报告。

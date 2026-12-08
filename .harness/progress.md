# Harness 进度与交接

> 本文件只记录导航信息。唯一任务状态见 `feature_list.json`；唯一验收结论见验证命令与 evidence。

## 当前交接（2026-12-08 19:03）

- 二次回归体检通过：单测 146、端到端 75、安全 28、企微加密回调 3 步全绿；8000/8010 健康，公网隧道可达，日志无 traceback。
- 真实库已清理：删掉 6 条早先 mock seed 的演示消息（`evt_`/`todo_` 前缀，备份 `data/umm-before-mock-cleanup-20261208-190023.db`）；自检会话 sender 归位。现剩 3 个会话：`wecom:YaoFeng`、`wecom:umm-selftest`、`dingtalk:姚锋`。
- followup 复测：企微按人发送 `channel=app` 成功并落 replies 表；按人失败不再降级群机器人。
- 仍需环境配合：企微后台回调 URL 换成 `https://rtxqer-ip-163-125-126-86.tunnelmole.net/webhook/wecom` 保存；飞书接收受 21001 限制；NFR-05 压测、Docker 真机未做。

## 上一轮交接（2026-12-08 18:45）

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

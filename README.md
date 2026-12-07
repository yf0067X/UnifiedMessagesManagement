# UnifiedMessagesManagement

多平台连接器与统一消息管理：在统一 Web 入口完成飞书、钉钉、企业微信等平台的消息接收、集中展示、处理、回复和状态回流，并提供可独立部署的比赛作品（智能应用创新开发大赛初赛项目）。

## 功能

- **统一接收**：飞书 webhook、钉钉 Stream 长连接、企业微信明文回调进来的消息，统一转成内部格式入库，重复投递按 `(平台, 事件ID)` 幂等去重。
- **集中展示**：三栏工作台，按平台/状态筛选，详情页能看到这条消息在管道里走到了哪一步、每次流转的时间线。
- **统一回复**：从详情页直接回复，优先回到消息原会话（钉钉 `sessionWebhook`、企微应用会话），凭证过期就降级到单聊/群机器人；失败按指数退避重试 5 次，仍失败则转死信（「已归档」），不会卡在「回复中」。页面上有两个注入开关，分别演示「重试救回来」和「重试打满进死信」。
- **待办聚合**：消息类型为 `todo` 时自动进待办清单，右侧抽屉跨平台汇总，可按平台/状态筛选、标记完成，顶栏徽标实时计数。
- **实时刷新**：SSE 推送，新消息、新待办、发送结果都会即时反映到页面。
- **可演练模式**：`mock` 模式下一键灌演示数据、造重复事件、造待办，不依赖任何平台凭证就能跑完整闭环。

## 目录结构

```
UnifiedMessagesManagement/
├── AGENTS.md                      # Agent 协作协议（所有 AI 工具先读）
├── .harness/                      # 任务状态、角色、门禁与证据
├── app.py                         # 应用入口（活跃实现）
├── config.py                      # 配置，全部走环境变量
├── core/                          # 消息总线、状态机、存储、待办聚合等核心逻辑
├── adapters/                      # 飞书 / 钉钉 / 企业微信 / 模拟数据适配器
├── web/                           # Web 界面（templates + static）
├── tests/                         # 单元测试（84 个）
├── contracts/                     # 可执行契约：消息 Schema、OpenAPI、DDL
├── docs/                          # 需求基线、设计文档、接入指南、部署与验证记录
│   └── design/                    # 架构、状态机、数据模型、界面与 ADR
├── Dockerfile / docker-compose.yml
├── requirements.txt               # 本地开发依赖
├── requirements-prod.txt          # 生产依赖（多一个 gunicorn）
└── demo/                          # 初赛提交快照（2026-11-17 final，只读参考）
    └── 统一消息管理_初赛提交/
```

根目录是活跃代码；`demo/` 是初赛提交那一刻的快照，用于答辩时对账，不再单独演进。

## 快速开始

**Windows 上最省事：双击 `start.bat`。** 它会自动用 `.venv` 里的解释器启动，浏览器自动打开 <http://127.0.0.1:8000>，登录 `demo / demo1234`。首次运行如果还没有虚拟环境，脚本会自己建并装依赖。停止服务用 `stop.bat`，或直接关掉那个命令行窗口。

**只为企业微信真实接收开公网（日常用这条）：** `.\scripts\wecom_online.ps1` —— 一条命令起 IPv6 中继 + 隧道，打印该填到企微后台的回调地址，`-Status` 看通不通，`-Restart` 换地址后重开。企业微信没有钉钉那种长连接，真实回调必须有公网地址，所以每次开机/换网跑一次、后台粘贴一次即可。

本地手动启动（开发）：

```bash
pip install -r requirements.txt
python app.py
```

生产部署（Linux 服务器 / 容器）用 gunicorn 线程 worker，不要直接跑开发服务器：

```bash
pip install -r requirements-prod.txt
gunicorn -k gthread -w 1 --threads 8 -b 0.0.0.0:8000 --timeout 120 app:create_app()
```

服务器一键脚本见 `scripts/deploy_vps.sh`，容器入口见 `Dockerfile`。SSE 长连接必须用 gthread，sync worker 会被一条长连接占死。

**一键体检（改完代码想知道有没有跑坏）：** `.\scripts\verify_all.ps1` —— 单测 130 条、端到端 75 项、安全 28 项、企业微信加密回调 3 步，全在一个临时实例上跑，不碰你的演示库，最后给一句「全绿 / 哪一项没过」。

默认 `UMM_MODE=real`：钉钉长连接收消息、三个平台的群机器人真发消息。想跑纯模拟把 `.env` 里的 `UMM_MODE` 改回 `mock`，不需要任何平台凭证也能跑通「接收 → 展示 → 处理 → 回复 → 状态回流」；离线验收脚本（`verify_all.ps1`）自己会钉 mock，不受这一行影响。右上角「待办」打开跨平台待办抽屉。

接真实平台看 `docs/飞书接入指南.md`、`docs/钉钉接入指南.md`、`docs/企业微信接入指南.md`；部署到 Linux 服务器或容器看 `docs/deployment.md`（含在 Ubuntu 22.04 + Python 3.12 上的实测记录）；跑起来之后的实测记录在 `docs/验证记录.md`。

## 项目 Harness

本仓库包含工具无关的 Harness 工程。DeepSeek Harness、WorkBuddy、其他 IDE Agent 或人工都使用同一份任务状态、角色权限、验证规则与交接协议，不依赖某个聊天会话的记忆。

### 初始化

```bash
# Linux / macOS / Git Bash
./init.sh

# Windows PowerShell
./init.ps1
```

或直接运行：

```bash
python .harness/scripts/harness.py bootstrap
python .harness/scripts/harness.py status
```

### 每个 AI 会话的入口

1. 阅读 `AGENTS.md` 和对应 `.harness/roles/*.md`。
2. 运行 `doctor`、`validate`、`status`，查看 Git 日志和 `.harness/progress.md`。
3. 只领取一个已解锁任务；`verification.ready=false` 时先补验证规则。
4. 用实际文件和可重跑命令验证，不手工修改 `passes`。
5. 更新交接并小步提交；未经明确批准不 push、不发布、不向真实用户发消息。

### 常用命令

```bash
python .harness/scripts/harness.py status
python .harness/scripts/harness.py verify TASK_ID
python .harness/scripts/harness.py gate G1
python .harness/scripts/harness.py ci
python -m unittest discover -s .harness/scripts -p "test_*.py"
```

人工任务额外使用 `--human-approved-by "真实姓名"`。DSH 角色与结构化输出映射见 `.harness/dsh/README.md`。

**外部信任锚**：GitHub 的 `main` 分支应启用强制 PR、CODEOWNERS Owner 审查和 `harness` 必需状态检查，配置见 `.github/CODEOWNERS`。CI 会运行 `history <BASE> HEAD`，把每个 `passes=false→true` 状态变化绑定到 Git 提交和独立证据；仓库内文件不能替代分支保护。

## 文档与当前计划

- `docs/index.md`：原始 Super Agent 管理计划。
- `docs/需求分析文档.md`：需求基线候选。
- `docs/harness-design.md`：Harness 架构与不变量。
- `docs/deployment.md`：本机 / 干净 Linux / Docker 三种部署方式与排错。
- `docs/design/`：架构、状态机、数据模型、界面说明与 ADR（DS-01~DS-05）。
- `contracts/`：可直接校验的消息 Schema、OpenAPI（含 SSE 事件契约）、DDL。
- `.harness/execution-plan.json`：2026-11-13 重排后的当前执行计划。

**Harness 任务仍是 0/33，但这不代表代码没跑起来。** `main` 上根目录已有一套可运行实现：118 个单测全绿（Windows 与 Ubuntu 22.04 都跑过），`scripts/acceptance_check.py` 的 75 项端到端检查全过，模拟模式闭环可演示，待办聚合已端到端打通，契约文件可用 `harness.py json/openapi` 校验。只是还没按 IM-01～IM-06 的边界逐个 `verify` 归档证据——那是流程账，不是功能账。G0 需要人工账号/连通证据，G1/G2 需按依赖逐步验证。实时状态以 `status` 命令为准。

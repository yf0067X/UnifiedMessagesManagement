# Harness 进度与交接

> 本文件只记录导航信息。唯一任务状态见 `feature_list.json`；唯一验收结论见验证命令与 evidence。

## 当前交接（2026-12-07）

- 当前分支：`main`（已把 `origin/main` 的 harness + demo 合入本地工作，合并提交 `691fe05`）。
- 代码位置：根目录（`app.py` / `core/` / `adapters/` / `web/` / `tests/`）是活跃实现；
  `demo/统一消息管理_初赛提交/` 只作为初赛提交快照保留，不再单独演进。
- 实测基线（2026-12-07 晚）：`python -m unittest discover -s tests` → **84 个用例全绿**（Windows 与 Ubuntu 22.04 + Python 3.12.11 均跑过）；
  `harness.py doctor` / `validate` / `pre-commit` 通过；`harness.py json contracts/message.schema.json` 与
  `harness.py openapi contracts/openapi.json` 通过；任务状态仍是 0/33。
- 本轮改动（两批）：
  1. 审查报告整改：mock 接口参数错误 500→400、模拟模式未签名回调默认 403、
     解析失败队列上限、飞书验签常量时间比较、异常文案脱敏、
     飞书/钉钉 token 失效即时刷新重发（NFR-02 后半）。
  2. 功能与契约：跨平台待办聚合（todos 表 + 3 个接口 + 右侧抽屉/徽标/SSE 联动）；
     幂等键由 `event_id` 单列唯一改为 `(platform, event_id)` 并带老库自动迁移（ADR 0002）；
     DS-01~DS-05 交付（`contracts/message.schema.json`、`openapi.json`、`schema.sql`，
     `docs/design/` 架构/状态机/数据模型/界面 + 3 篇 ADR）；`docs/deployment.md` 干净 Linux 演练记录。
- 已完成的落地大项：待办聚合（原 Should 级）、DS-01~DS-05 契约与 ADR、NFR-08 首次干净 Linux 部署演练
  （Ubuntu 22.04 venv + gunicorn 实测；Docker 路径因云主机是嵌套容器、无 mount/unshare 权限未能实测）。
- 唯一推荐下一动作：由真人以真实姓名批准 `PREP-01` / `PREP-02`（`PREP-03` 需真实收发截图），
  再按依赖给 `DS-01`～`DS-05`、`IM-*` 补 `verification` 并逐个 `verify`。
  在这之前直接 `verify IM-*` 一定失败，不是代码问题。
- 仍未完成：NFR-05 并发压测、NFR-08 第二次部署演练（换环境复跑）、
  Docker 镜像实际构建验证（需有容器特权或真机）。
- 风险：本机与云主机都没有可用的 Docker 构建环境，`DP-01/DP-02` 仍无法实测；飞书接收仍受租户策略阻塞。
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

# 人工任务交接清单（需本人确认 / 录制 / 复核）

> 对应 harness 中 `human_required=true` 的任务。按项目红线，这些项的批准人必须是真实本人，AI 不得代填姓名、不得伪造证据。机器侧规则、文档、单测与产物已就绪；本清单列出每项为什么必须本人做、本人要做什么、解锁命令与前置依赖。
>
> 批准人占位 `<本人真实姓名>`：请在本人确认后，把命令中的占位替换为真实姓名（与参赛报名一致）。

## 一、人工任务一览与解锁顺序

依赖链：`PREP-01` → … → `PREP-03` 解锁 G1/G2/G3；`QA-04` 依赖初赛材料；`DP-02` 依赖 DP-01；`CL-02/04` 在最后。必须按上游通过顺序逐级 verify，不能跳级。

| 任务 | 门禁 | 本人要做的事 | 不能 AI 代做的原因 | 解锁命令 |
|---|---|---|---|---|
| PREP-01 | G0 | 确认组队报名与抽签结果、赛题 A 已锁定可追溯 | 报名/抽签结果属外部事实确认，须本人认可 | `python .harness/scripts/harness.py verify PREP-01 --human-approved-by <本人真实姓名>` |
| PREP-03 | G0 | 确认至少一个平台真实收发连通；其他平台状态如实记录；证据不含密钥 | 真实收发证据须本人眼见确认 | `python .harness/scripts/harness.py verify PREP-03 --human-approved-by <本人真实姓名>` |
| IM-03 | G3 | 在飞书测试企业内确认验签接收、API 发送、Token 管理真实收发成功，归档 M1 证据 | 真实企业收发结果须本人核对 | `python .harness/scripts/harness.py verify IM-03 --human-approved-by <本人真实姓名>` |
| IM-04 | G3 | 在钉钉测试企业内确认 Adapter 双向收发成功，归档 M2 证据 | 同上 | `python .harness/scripts/harness.py verify IM-04 --human-approved-by <本人真实姓名>` |
| QA-04 | G4 | 复核初赛提交包：设计文档、可行性、验证证据、可运行源码四项齐备；核对远程仓库链接与提交历史 | 提交包完整性与仓库历史须人工复核 | `python .harness/scripts/harness.py verify QA-04 --human-approved-by <本人真实姓名>` |
| DP-02 | G5 | 在两个独立干净 Linux 环境各做一次从零部署；保留命令、日志、健康检查与时间记录；失败记录不得删除 | 纯净环境演练是实操证据，无法在本机模拟 | `python .harness/scripts/harness.py verify DP-02 --human-approved-by <本人真实姓名>` |
| CL-02 | G6 | 录制 5~8 分钟单一业务闭环演示视频，含状态回流；复核时长与内容 | 视频必须本人出镜/操作录制 | `python .harness/scripts/harness.py verify CL-02 --human-approved-by <本人真实姓名>` |
| CL-04 | G6 | 完成一次模拟答辩；对架构、部署、状态流转问题给出证据化回答；实测本地兜底环境可启动 | 答辩与人机演练须本人完成 | `python .harness/scripts/harness.py verify CL-04 --human-approved-by <本人真实姓名>` |

## 二、各任务准备事项

### PREP-01 报名锁定赛题 A
- 确认参赛报名已提交、抽签/选题结果为赛题 A。
- 留存报名成功截图或页面链接（证据归档用，不含密钥）。

### PREP-03 真实收发连通证据
- 早期实测闭环已形成：飞书外部群双向、钉钉内部群 Stream、企微应用单聊均有实测记录（见 `docs/验收记录-功能测试.md`）。
- 本人在三端客户端确认一条入站、一条回信可见后，即可确认本项；manifest 如实记录各平台状态，不写入任何 Secret/Token/加签密钥。

### IM-03 / IM-04 平台 Adapter 纵切
- 前置：PREP-03 已确认、核心服务（IM-02）就绪。
- 本人在测试企业/群内各发一条消息，确认后端入库并能从统一入口回复成功。
- 证据：入站消息记录、出站回执/平台 msgid、前端时间线截图，归入 `.harness/evidence/` 对应任务目录。

### QA-04 初赛提交包核查
- 前置：DS-07 初赛设计、QA-01/02/03 测试与走查记录就绪。
- 本人逐项核对：设计文档、可行性分析、验证证据、可运行源码四项齐备；远程仓库链接与提交历史可追溯。

### DP-02 两次纯净环境部署演练
- 前置：DP-01 Docker 包就绪。
- 在两台（或两次重置后的）干净 Linux 环境按 `docs/deployment.md` 从零部署，记录每条命令、输出、`/healthz` 结果与时间；失败步骤保留不删。

### CL-02 演示视频
- 前置：CL-01 闭环打磨完成、DP-02 演练完成。
- 只演示一个完整闭环（接收→入库→展示→处理→回复→状态回流），时长 5~8 分钟，配必要讲解。

### CL-04 模拟答辩
- 前置：CL-02 视频、CL-03 决赛文档就绪。
- 自述一次模拟答辩；架构选型、部署方式、状态流转、异常降级等问题要有证据化回答；最后启动本地兜底环境确认可运行。

## 三、当前机器侧基线（供答辩/复核参考）

- 本地单测 166 全绿；`harness validate`、`harness ci` 通过。
- 服务器 `81.71.129.36`：`/healthz` `ok`、`mode=real`、钉钉 Stream 在线，`umm-app` healthy。
- 交付文档：初赛 `docs/submissions/preliminary-design.md`、决赛 `docs/submissions/final-design.md`、部署 `docs/deployment.md`、QA 记录 `docs/testing/`。

## 四、注意事项

- 批准人姓名必须与参赛主体一致；AI 不会在任何命令里代填该字段。
- 证据归档只保存退出码、文件 SHA-256 与可复现命令；密钥、Token、加签密钥一律不入库、不进报告。
- 上游未通过前，下游 verify 会被依赖校验拦下，属正常门禁行为，不要通过降低阈值或删用例来取得通过。

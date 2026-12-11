# 部署说明

三种跑法，按用途挑。**「干净 Linux 演练」这一列是实测过的**，Docker 这一列在本次云主机上没能实测，原因写在[文末](#docker-为什么这次没验成)。

| 场景 | 方式 | 状态 |
|---|---|---|
| 本机演示 / 开发 | `pip install -r requirements.txt` + `python app.py` | Windows 与 Linux 均实测通过 |
| 服务器长期运行 | venv + gunicorn（gthread）+ systemd | 云主机实测通过（Ubuntu 22.04 / Python 3.12.11 / gunicorn 27.0.1） |
| 容器化 | `docker compose up -d` | 文件已就绪；静态审查 + Linux 依赖层等价验证通过，镜像 build/run 受当前环境限制未实测（见下） |

---

## 一、快速开始（本机）

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # 按需填写，模拟模式全空也能跑
python app.py
```

浏览器打开 <http://127.0.0.1:8000>，用 `demo / demo1234` 登录。默认模拟模式，不需要任何平台凭证。

---

## 二、干净 Linux 部署（实测步骤）

### 演练环境

| 项 | 值 |
|---|---|
| 系统 | Ubuntu 22.04.5 LTS |
| Python | 3.12.11（`/opt/python3.12/bin/python3`，系统自带的 3.10 也能跑） |
| 关键依赖 | Flask 3.1.3、gunicorn 27.0.1 |
| 前置条件 | 只需 `python3`、`curl`、能访问 pypi；不需要 root，不需要数据库服务 |

### 步骤

```bash
# 1. 拿到代码（git clone 或解压发布包都行）
git clone https://github.com/265532/UnifiedMessagesManagement.git umm
cd umm

# 2. 虚拟环境 + 依赖
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-prod.txt      # 比 requirements.txt 多一个 gunicorn

# 3. 配置
cp .env.example .env
# 至少改这三项：UMM_USER / UMM_PASSWORD / UMM_SECRET_KEY
# UMM_SECRET_KEY 留空也能跑，但每次重启会话失效、所有人都被踢下线
sed -i 's/^UMM_USER=.*/UMM_USER=demo/; s/^UMM_PASSWORD=.*/UMM_PASSWORD=demo1234/' .env
echo "UMM_SECRET_KEY=$(head -c 24 /dev/urandom | base64)" >> .env

# 4. 启动
gunicorn -k gthread -w 1 --threads 8 --graceful-timeout 10 \
         -b 0.0.0.0:8000 "app:create_app()"

# 5. 探活
curl -s http://127.0.0.1:8000/healthz
```

**`-k gthread -w 1 --threads 8` 不是随便写的**：`/api/stream` 是 SSE 长连接，一个连接会占住一个线程。用默认的 `sync` worker 时，一个人打开页面就会把唯一的 worker 占死，其它请求全部排队。单 worker 是因为 SQLite 靠进程内锁保证写串行，多 worker 反而会出现跨进程写冲突。

### 演练结果

| 检查项 | 结果 |
|---|---|
| 全新 venv 装依赖 | 通过（Flask 3.1.3 装好，`pip` 无报错） |
| 单测全量 | **84 个用例全部通过，耗时 1.97s** |
| `/healthz` | 200，`{"status":"ok","mode":"mock",...}` |
| 登录 | `{"ok":true,"user":"demo"}` |
| 首页 | 200，6.5 KB，待办抽屉与徽标节点都在 |
| 模拟收消息 | `{"result":"accepted","status":"stored"}` |
| 造待办 + 列表 | `count=1`，带平台标签、截止日期、逾期标记 |
| 非法平台（wecom） | 400 |
| 未签名 webhook（mock 模式） | 403 |
| SSE | 收到 `retry: 3000` 与 `pipeline` 事件，格式正确 |
| SSE 并发 | 2 条长连接在线时，普通接口响应 45~57ms，未被阻塞 |
| 重启持久化 | 3 条消息、2 条未完成待办在重启后仍在 |
| `python app.py` 直接启动 | 200，日志正常提示「库里已有数据，跳过演示数据注入」 |

### 本次演练暴露并已修掉的问题

**1. 重启时端口被占，新进程起不来。**
第一次用 `kill <pid>` 停 gunicorn，紧接着起新进程，日志报 `Connection in use: ('127.0.0.1', 8000)`。原因是旧 master 的优雅退出被 SSE 长连接拖住了：有一条浏览器/curl 连接还挂着，worker 要等连接断开或超时才退出，实测拖了约 25 秒。

对策：启动参数加 `--graceful-timeout 10`，并在运维脚本里「先停、等端口释放、再起」，不要连续执行。用 systemd 时 `TimeoutStopSec=15` 兜底。

**2. `.dockerignore` 漏了本地虚拟环境。**
原文件排除了 `.env`、`data`、日志，但没排除 `.venv`，本地建过虚拟环境后构建上下文会平白多出几十 MB。已补 `.venv` / `venv` / `*.log`。

**3. SSE 长连接会拖慢停机，需要在文档里写死 worker 类型。**
这条不是 bug，是部署约束：`sync` worker + SSE = 单点阻塞。已在上面参数说明和下面的 Nginx 配置里都写清楚。

### 生产环境补充配置

**systemd**（`/etc/systemd/system/umm.service`）：

```ini
[Unit]
Description=Unified Messages Management
After=network.target

[Service]
Type=simple
User=umm
WorkingDirectory=/opt/umm
EnvironmentFile=/opt/umm/.env
ExecStart=/opt/umm/.venv/bin/gunicorn -k gthread -w 1 --threads 8 --graceful-timeout 10 -b 127.0.0.1:8000 "app:create_app()"
Restart=always
RestartSec=3
TimeoutStopSec=15

[Install]
WantedBy=multi-user.target
```

**Nginx**（SSE 必须关缓冲，否则事件被攒住，页面看着像「不刷新」）：

```nginx
location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_buffering off;          # SSE 关键
    proxy_read_timeout 3600s;     # 长连接别被 60s 默认值掐断
}

location /api/stream {
    proxy_pass http://127.0.0.1:8000;
    proxy_http_version 1.1;
    proxy_set_header Connection "";
    proxy_buffering off;
    proxy_cache off;
    proxy_read_timeout 24h;
    chunked_transfer_encoding off;
}
```

**反向代理后要注意**：飞书/钉钉回调需要外网可达的 HTTPS 地址；`/webhook/<platform>` 必须能穿过代理。`X-Forwarded-For` 场景下应用没做 IP 白名单，鉴权只靠平台签名，别把 mock 模式的匿名回调开到公网。

---

## 三、Docker

```bash
cp .env.example .env      # 可选，compose 会读同名变量
docker compose up -d --build
docker compose logs -f
```

镜像基于 `python:3.12-slim`，内置 `HEALTHCHECK`（打 `/healthz`），装 `requirements-prod.txt`（含 gunicorn），默认用 gunicorn gthread 启动（见 `Dockerfile` CMD）。`data/` 通过 volume 挂到宿主机，容器重建不丢演示数据。注意：自动灌演示数据只在 `python app.py` 开发启动时发生；gunicorn 启动不会自动 seed，空库需要在页面用演示推送/种子接口补，或临时把 compose 的 `command` 覆盖为 `python app.py`。

### Docker 为什么这次没验成

云主机本身就是一个容器，没有特权命名空间。装好 docker 29.1.3 并手动拉起 `dockerd` 后，构建仍然失败：

```
docker build  → unshare: operation not permitted
buildx        → failed to mount ...: operation not permitted
```

这是嵌套容器拿不到 mount/unshare 权限导致的，不是 Dockerfile 的问题。本机（Windows）也没有安装 Docker Desktop / WSL 发行版，两侧都拿不到容器守护进程。

**本轮已完成的等价核对：**

- 入口：`gunicorn ... app:create_app()` 指向 `app.py` 模块级工厂函数，可解析。
- 依赖闭合：源码第三方导入只有 `flask`、`cryptography`、`dingtalk-stream`，均在 `requirements.txt` 声明；`gunicorn` 在 `requirements-prod.txt`。
- 镜像分层：依赖先单独 COPY 安装，代码后 COPY；`.dockerignore` 已排除 `.env`、`data/`、`*.db`、`.venv`、`__pycache__`、日志等。
- 环境变量：compose 已透传 config.py 读取的全部 `UMM_*`、飞书 / 钉钉 / 企微凭证变量（本轮补齐了原先漏接的 `WECOM_*` 及钉钉加签、默认收件人等可选项）。
- Linux 依赖层：在云主机干净 venv 复装 `Flask 3.1.3 / cryptography 51.0.1 / dingtalk-stream 0.24.3 / gunicorn 27.0.1` 无报错，gunicorn CLI 可运行。

**仍未执行的部分：** 镜像实际 `docker build` 与容器 `docker run` 冒烟。有条件时在装了 Docker 的真机上补一次：

```bash
docker compose up -d --build
curl -s http://127.0.0.1:8000/healthz   # 期望 {"status":"ok",...}
```

上面的 Linux 演练走的是 venv + gunicorn 路径，功能层面与容器内启动等价。

---

## 四、环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `UMM_MODE` | `mock` | `mock` 不需要平台凭证；`real` 走真实收发 |
| `UMM_HOST` / `UMM_PORT` | `127.0.0.1` / `8000` | 只对 `python app.py` 生效，gunicorn 用 `-b` 指定 |
| `UMM_USER` / `UMM_PASSWORD` | `demo` / `demo1234` | 唯一登录账号 |
| `UMM_SECRET_KEY` | 随机 | 会话签名密钥，多实例/重启要保持一致 |
| `UMM_DINGTALK_STREAM` | `0` | 1=启用钉钉 Stream 长连接接收真实消息 |
| `UMM_ALLOW_UNSIGNED_WEBHOOK` | `0` | mock 模式下是否接受未签名回调，演示用，别在公网开 |
| `UMM_PARSE_FAILED_LIMIT` | `200` | 解析失败堆积上限，超限直接拒收 |
| `FEISHU_APP_ID` / `FEISHU_APP_SECRET` / `FEISHU_VERIFICATION_TOKEN` | 空 | 飞书自建应用 |
| `FEISHU_WEBHOOK_URL` | 空 | 飞书群机器人，填了发送走它 |
| `DINGTALK_APP_KEY` / `DINGTALK_APP_SECRET` | 空 | 钉钉企业内部应用 |
| `DINGTALK_WEBHOOK_URL` / `DINGTALK_WEBHOOK_SECRET` | 空 | 钉钉群机器人（加签才需要 secret） |
| `DINGTALK_DEFAULT_USER_ID` | 空 | 单聊回复的收件人 userId，不能填加密的 senderId |
| `WECOM_CORP_ID` / `WECOM_CORP_SECRET` / `WECOM_AGENT_ID` | 空 | 企业微信自建应用，发应用消息用 |
| `WECOM_WEBHOOK_URL` | 空 | 企业微信群机器人，填了发送走它，不需要上面前三项 |
| `WECOM_TOKEN` / `WECOM_ENCODING_AES_KEY` | 空 | 企业微信回调验签；AES 解密官方 XML 回调尚未实现 |
| `WECOM_DEFAULT_USER_ID` | 空 | 应用消息默认收件人 userid，留空则用会话 ID 当 userid |

完整模板见 `.env.example`。

---

## 五、排错

| 现象 | 原因 | 处理 |
|---|---|---|
| 页面能开，列表不更新 | Nginx 缓冲了 SSE | `proxy_buffering off`，确认 `X-Accel-Buffering: no` |
| 只有一个用户能用，其他人打开卡住 | 用了 `sync` worker | 换 `-k gthread --threads 8` |
| 重启报 `Address already in use` | 旧进程被 SSE 拖住没退干净 | 等端口释放，或 `--graceful-timeout 10` |
| 登录后马上掉线 | `UMM_SECRET_KEY` 每次启动都变 | 固定写进 `.env` |
| 飞书保存回调地址失败 | 没回 `challenge` 或被 403 拦了 | 确认 `/webhook/feishu` 可达；mock 模式需 `UMM_ALLOW_UNSIGNED_WEBHOOK=1` |
| 钉钉真实消息收不到 | 没装 `dingtalk-stream` 或没填 Key/Secret | 看 `/healthz` 的 `dingtalk_stream.missing` |
| 回复报「无效人员」 | 用了回执里加密的 `senderId` | 填 `DINGTALK_DEFAULT_USER_ID`（通讯录里的真实 userId） |
| 数据看着像被清空 | 误点了「清空重来」 | 无自动备份，重灌演示数据；生产环境请定期备份 `data/umm.db` |

备份建议：`sqlite3 data/umm.db ".backup data/umm-$(date +%F).db"`，配合 cron 每天一次；SQLite 支持在线备份，不用停服务。

## 六、故障排查与回滚

### 故障排查定位顺序

1. 先看 `GET /healthz`：确认 `mode`、缺失凭证告警、钉钉 Stream 是否在线。
2. 看服务日志（`docker logs umm-app` 或 journalctl）：定位入站是否到达、验签是否通过、出站落在哪一步失败。
3. 查数据库 `traces` 表：按 `message_id` 回看每步状态与错误详情。
4. 对照上文「五、排错」表逐项排除。

### 回滚步骤

- **代码回滚**：把源码切回上一个可用提交（或上一发布包），重新执行依赖安装与启动命令；gunicorn / compose 会按新代码重启。
- **数据回滚**：用最近一次 `.backup` 快照替换 `data/umm.db`；回滚前先备份当前库，避免覆盖丢失。
- **配置回滚**：`.env` 改动先备份再改；回滚时恢复上一版 `.env` 并重启会话才生效。
- **不可回滚项**：平台侧已发出的消息、外部群成员关系、已发布的应用版本无法由后端撤销，需在对应开放平台后台手动处理。
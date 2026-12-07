#!/usr/bin/env bash
# 把统一消息管理部署到一台公网 Linux 服务器（Ubuntu 20.04+ / Debian 11+）。
#
# 为什么用 gunicorn(gthread) 而不是 Flask 自带服务器：自带服务器只适合本地开发，
# 生产要用 WSGI 服务器。SSE 长连接必须用线程 worker（gthread），sync worker 会被一条
# 长连接占死；访问量不大，所以只开 1 个 worker、8 条线程。这里不挂 nginx，少一层
# 「502/504 不知道错在哪」的坑；要 https 再在前面挂 Caddy 自动签证书。
#
# 用法（在服务器上，root 执行，且当前目录是项目根目录）：
#   sudo bash scripts/deploy_vps.sh                 # 默认装到 /opt/umm，监听 80
#   sudo bash scripts/deploy_vps.sh --port 8080     # 换端口（企业微信回调只认 80/443）
#   sudo bash scripts/deploy_vps.sh --no-start      # 只装不启动，用来先看脚本干了什么
#
# 装完会打印访问地址；企业微信「接收消息」的 URL 填 http://<公网IP>/webhook/wecom
# （有域名和证书才是 https，没域名用 http + 80 端口同样能保存成功）。

set -euo pipefail

APP_DIR="/opt/umm"
APP_USER="umm"
SERVICE="umm"
PORT=80
START=1

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dir)      APP_DIR="$2"; shift 2 ;;
        --port)     PORT="$2"; shift 2 ;;
        --no-start) START=0; shift ;;
        -h|--help)  sed -n '2,16p' "$0"; exit 0 ;;
        *) echo "不认识的参数：$1"; exit 1 ;;
    esac
done

if [[ $EUID -ne 0 ]]; then
    echo "要用 root 跑：sudo bash scripts/deploy_vps.sh"
    exit 1
fi

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ ! -f "$SRC/app.py" ]]; then
    echo "当前目录不像项目根（找不到 app.py）：$SRC"
    exit 1
fi

echo "[1/6] 装系统依赖"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip rsync >/dev/null

echo "[2/6] 建运行用户与目录：$APP_DIR"
if ! id -u "$APP_USER" >/dev/null 2>&1; then
    useradd --system --create-home --shell /usr/sbin/nologin "$APP_USER"
fi
mkdir -p "$APP_DIR"

# 用 rsync 而不是 cp -r：重复部署时只同步变化，且不会把 .venv、data 目录一起搬过去
rsync -a --delete \
    --exclude '.venv' --exclude 'data' --exclude '__pycache__' \
    --exclude '.git' --exclude '*.log' --exclude '.harness' \
    "$SRC"/ "$APP_DIR"/

echo "[3/6] 建虚拟环境并装依赖"
if [[ ! -x "$APP_DIR/.venv/bin/python" ]]; then
    python3 -m venv "$APP_DIR/.venv"
fi
"$APP_DIR/.venv/bin/pip" install -q --upgrade pip
# 生产依赖含 gunicorn（requirements-prod.txt 已 -r requirements.txt）
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements-prod.txt"

echo "[4/6] 准备配置"
mkdir -p "$APP_DIR/data"
if [[ ! -f "$APP_DIR/.env" ]]; then
    if [[ -f "$SRC/.env" ]]; then
        cp "$SRC/.env" "$APP_DIR/.env"
        echo "     已从项目目录复制 .env（含各平台凭证）"
    else
        echo "     没有 .env，先按模拟模式跑；要接真实平台就把 .env 放进来再重启"
    fi
fi
chown -R "$APP_USER":"$APP_USER" "$APP_DIR"

echo "[5/6] 写 systemd 服务"
cat > "/etc/systemd/system/${SERVICE}.service" <<EOF
[Unit]
Description=Unified Messages Management
After=network.target

[Service]
Type=simple
User=${APP_USER}
WorkingDirectory=${APP_DIR}
Environment=UMM_HOST=0.0.0.0
Environment=UMM_PORT=${PORT}
Environment=UMM_OPEN_BROWSER=0
# 80 端口属于特权端口，给这一个能力就够，不必整个服务用 root 跑
AmbientCapabilities=CAP_NET_BIND_SERVICE
ExecStart=${APP_DIR}/.venv/bin/gunicorn -k gthread -w 1 --threads 8 -b 0.0.0.0:${PORT} --timeout 120 app:create_app()
Restart=always
RestartSec=3
StandardOutput=append:${APP_DIR}/data/service.log
StandardError=append:${APP_DIR}/data/service.log

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload

if [[ $START -eq 1 ]]; then
    systemctl enable --now "$SERVICE"
    sleep 3
    if ! systemctl is-active --quiet "$SERVICE"; then
        echo "服务没起来，最近日志："
        tail -n 30 "$APP_DIR/data/service.log" || true
        exit 1
    fi
fi

echo "[6/6] 本机自检"
if curl -sf -m 5 "http://127.0.0.1:${PORT}/healthz" >/dev/null; then
    echo "     本地 /healthz 正常"
else
    echo "     本地 /healthz 没通，看 ${APP_DIR}/data/service.log"
fi

IP="$(curl -s -m 5 https://api.ipify.org || echo '<公网IP>')"
echo
echo "部署完成。"
echo "  访问：http://${IP}$([[ $PORT -ne 80 ]] && echo ":${PORT}")/"
echo "  企业微信回调：http://${IP}$([[ $PORT -ne 80 ]] && echo ":${PORT}")/webhook/wecom"
echo "  日志：${APP_DIR}/data/service.log    服务：systemctl status ${SERVICE}"
echo
echo "别忘了在云厂商控制台的安全组里放行 ${PORT} 端口，否则外面还是连不上。"
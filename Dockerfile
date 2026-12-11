FROM python:3.12-slim

WORKDIR /app

# 依赖单独一层，改代码时不用重装依赖。
# 生产镜像装 requirements-prod.txt：在基础依赖之上补 gunicorn。
COPY requirements.txt requirements-prod.txt ./
# 腾讯云内网 PyPI 镜像（广州实例），境外直连过慢；离线环境去掉 -i 回退官方源。
RUN pip install --no-cache-dir -i https://mirrors.cloud.tencent.com/pypi/simple -r requirements-prod.txt

COPY . .

ENV UMM_HOST=0.0.0.0 \
    UMM_MODE=mock \
    PYTHONUNBUFFERED=1

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0) if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).status == 200 else sys.exit(1)"

# SSE 长连接必须用 gthread（线程）worker，sync worker 会被一条 SSE 占死；
# 钉钉长连接是单进程单例，所以只开 1 个 worker、8 条线程。
# 上线接真平台时记得用环境变量覆盖 UMM_MODE=real 并填好凭证。
CMD ["gunicorn", "-k", "gthread", "-w", "1", "--threads", "8", \
     "-b", "0.0.0.0:8000", "--timeout", "120", "app:create_app()"]

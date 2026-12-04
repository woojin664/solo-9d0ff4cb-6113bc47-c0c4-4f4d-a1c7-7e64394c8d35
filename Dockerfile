# 冷库门 Wi-Fi 换点扫码逾期演练台
# 构建：docker compose build   启动：docker compose up --build
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# 先装依赖（利用层缓存）
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 再拷应用代码（纯标准库 + Flask，无前端构建步骤）
COPY simengine.py plan_store.py app.py ./
COPY templates ./templates
COPY static ./static

# 计划编号文件存储目录：Compose 会把命名卷挂到 /app/data，
# 两个 gunicorn worker 共享该目录，容器/服务重启后编号在 15 分钟 TTL 内仍可用。
RUN mkdir -p /app/data/plans

EXPOSE 5000

HEALTHCHECK --interval=10s --timeout=5s --start-period=5s --retries=6 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:5000/api/health', timeout=3).status==200 else 1)"

# 容器内用 gunicorn 提供服务；本地开发也可直接 python app.py
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "2", "--timeout", "30", "app:app"]

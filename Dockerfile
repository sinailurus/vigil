# 运行容器内以 root 跑（NAS 单容器惯例）：pid: host 模式下
# 读宿主机 /proc/1/mounts 与挂载表需要与宿主 init 同级权限。
# 想收敛权限可改非 root 用户，代价是分区挂载点显示「-」。
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ app/
COPY static/ static/

ENV VIGIL_DATA_DIR=/data
EXPOSE 8686

HEALTHCHECK --interval=60s --timeout=8s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8686/api/health',timeout=6).status==200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8686"]

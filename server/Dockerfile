FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    OTA_DATA_DIR=/data \
    OTA_PORTAL_DIR=/app/portal \
    OTA_NOTIFY_DIR=/app

WORKDIR /app

RUN groupadd -g 1000 otauser \
    && useradd -u 1000 -g 1000 -m -s /usr/sbin/nologin otauser \
    && mkdir -p /data/artifacts /app/portal /app/notify \
    && chown -R 1000:1000 /data /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY app/ /app/app/
RUN chown -R 1000:1000 /app/app

USER 1000:1000

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; r = urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3); assert r.status == 200"

CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--no-server-header"]

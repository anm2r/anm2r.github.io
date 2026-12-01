# صورة واحدة للواجهة والعامل — تعمل على amd64 وarm64 (Ampere A1)
# صورة Playwright الرسمية تحوي Chromium واعتمادياته.
FROM mcr.microsoft.com/playwright/python:v1.54.0-noble

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=Asia/Riyadh \
    RASED_DATA_DIR=/data RASED_SECRETS_DIR=/secrets RASED_IN_DOCKER_VOLUME=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt pytest
COPY rased ./rased
COPY tests ./tests
COPY scripts ./scripts
RUN useradd -m -u 10001 rased && mkdir -p /data /secrets && chown -R rased /data /secrets
USER rased
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/healthz',timeout=4)" || exit 1
CMD ["python", "-m", "rased", "serve"]

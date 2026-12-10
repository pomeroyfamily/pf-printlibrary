# Print Library (PL) - find and organize 3MF/STL model files.
FROM python:3.13-slim

LABEL org.opencontainers.image.title="Print Library" \
      org.opencontainers.image.description="Find and organize 3MF/STL model files across the NAS and PCs" \
      org.opencontainers.image.source="https://github.com/pomeroyfamily/pf-printlibrary" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PL_DATA=/data \
    PL_HOST=0.0.0.0 \
    PL_PORT=8770

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app

# Runs as user 568 (TrueNAS "apps" user). /data must be writable by 568; model folders are mounted read-only.
RUN mkdir -p /data && chown 568:568 /data
USER 568:568
VOLUME ["/data"]
EXPOSE 8770

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/status' % os.environ.get('PL_PORT','8770'), timeout=4)"

CMD ["python", "-m", "app"]

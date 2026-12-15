# syntax=docker/dockerfile:1.7
FROM python:3.12-slim-bookworm

ARG VERSION=dev
ARG REVISION=local
LABEL org.opencontainers.image.title="StreamSlinger" \
      org.opencontainers.image.description="Paste a stream page URL, get a VLC-friendly HLS link (LAN-only)" \
      org.opencontainers.image.source="https://github.com/kunf/streamSlinger" \
      org.opencontainers.image.url="https://github.com/kunf/streamSlinger" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${VERSION}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PORT=8088 \
    CONFIG_DIR=/config \
    PUID=99 \
    PGID=100 \
    UPDATE_YTDLP_ON_START=true \
    STREAMSLINGER_VERSION=${VERSION} \
    STREAMSLINGER_REVISION=${REVISION}

# ffmpeg: dash/file -> HLS remux; util-linux: setpriv; libatomic1: needed by Playwright's bundled node driver
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates util-linux libatomic1 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt \
 && playwright install --with-deps chromium \
 && chmod -R a+rX /ms-playwright \
 && rm -rf /var/lib/apt/lists/* /root/.cache

COPY app/ ./app/
COPY web/ ./web/
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod 0755 /usr/local/bin/entrypoint.sh \
 && mkdir -p /config

EXPOSE 8088
VOLUME ["/config"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import os,sys,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('PORT','8088'), timeout=4); sys.exit(0)" || exit 1

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port \"${PORT:-8088}\" --proxy-headers --forwarded-allow-ips='*'"]

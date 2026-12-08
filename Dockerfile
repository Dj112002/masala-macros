# syntax=docker/dockerfile:1

# ---------- Stage 1: build Tailwind CSS (standalone CLI, no Node.js) ----------
FROM debian:bookworm-slim AS css
ARG TAILWIND_VERSION=v4.3.5
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY scripts/install_tailwind.sh scripts/
RUN TAILWIND_VERSION=${TAILWIND_VERSION} sh scripts/install_tailwind.sh
COPY app/templates app/templates
COPY app/static app/static
RUN bin/tailwindcss -i app/static/src/input.css -o app/static/css/app.css --minify

# ---------- Stage 2: runtime ----------
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_ENV=production \
    PORT=8000

WORKDIR /app
RUN useradd --create-home --uid 10001 appuser

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
COPY --from=css /build/app/static/css/app.css app/static/css/app.css
RUN mkdir -p instance && chown -R appuser:appuser instance

USER appuser
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/health', timeout=3)" || exit 1

# PORT is set by Render/Railway at runtime; default 8000 locally.
CMD ["sh", "-c", "exec gunicorn --bind 0.0.0.0:${PORT} --workers 1 --threads 4 --timeout 120 --access-logfile - wsgi:app"]

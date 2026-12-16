# Backend image for the hub deployment only. Desktop installs run from source
# via launcher.py and never use this.
#
# Build context is the repo root: docker build -f backend/Dockerfile .
FROM node:24-slim AS frontend

WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
# vite.config.ts reads ../brand/brand.json. Without it the web app is built
# with the defaults, which have every opt-in feature off: the hub's pages for
# Bank, QuickBooks, Skills and Pipeline were missing for that reason.
COPY brand/ /brand/
COPY frontend/ ./
# Mode "hub" selects .env.hub — same-origin API, wss:// sockets.
RUN npm run build -- --mode hub

# Trixie (Debian 13) carries OpenSSL 3.5 and a current ca-certificates; the
# desktop runs 3.14 too, so the hub and the installs share one interpreter.
FROM python:3.14-slim-trixie

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Dependencies resolve from uv.lock in their own layer so source edits don't
# trigger a full reinstall.
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY backend/ .
COPY brand/ ./brand/
COPY --from=frontend /build/dist ./static

ENV PATH="/opt/venv/bin:$PATH" \
    HOST=0.0.0.0 \
    PORT=8000 \
    STORAGE_ROOT=/data/documents \
    MPLCONFIGDIR=/data/matplotlib

RUN groupadd -r app && useradd -r -g app app \
    && mkdir -p /data/documents /data/matplotlib \
    && chown -R app:app /data /app

USER app
EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]

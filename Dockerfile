# syntax=docker/dockerfile:1
# Multi-stage: compile apkeep (Rust) → Python runtime with FastAPI.
# BuildKit caches cargo & pip between rebuilds for maximum speed.

# ── Stage 1: Rust builder ─────────────────────────────────────────────────────
FROM rust:1-bookworm AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    git pkg-config libssl-dev ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src

# Force cache invalidation if upstream repo changes
ADD https://api.github.com/repos/benedikt90/apkeep/git/refs/heads/master /tmp/apkeep-version.json

RUN git clone --depth 1 https://github.com/benedikt90/apkeep.git .
RUN sed -i 's/gpa\.set_auth_token(auth)/gpa.set_aas_token(auth)/' src/download_sources/google_play.rs

# Cache cargo registry & build artifacts between rebuilds
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/src/target \
    cargo build --release && \
    cp /src/target/release/apkeep /usr/local/bin/apkeep

# ── Stage 2: Python runtime ───────────────────────────────────────────────────
FROM python:3.12-slim-bookworm

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates file libssl3 \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user
RUN groupadd -r appuser && useradd -r -g appuser -s /sbin/nologin appuser

WORKDIR /app

# Cache pip dependencies between rebuilds
COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --no-cache-dir -r requirements.txt

# Bring in compiled apkeep binary
COPY --from=builder /usr/local/bin/apkeep /usr/local/bin/apkeep
RUN chmod +x /usr/local/bin/apkeep

# Application code
COPY . .

# Runtime directories (bind-mounted at compose level, but ensure they exist)
RUN mkdir -p /downloads /data && chown -R appuser:appuser /downloads /data /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    APKEEP_PORT=8090 \
    DOWNLOADS_DIR=/downloads \
    DATA_DIR=/data

EXPOSE 8090

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8090/')" || exit 1

USER appuser

# Gunicorn + Uvicorn worker = production-grade concurrency
CMD ["gunicorn", "main:app", "-k", "uvicorn.workers.UvicornWorker", \
     "--bind", "0.0.0.0:8090", \
     "--workers", "2", \
     "--access-logfile", "-", \
     "--error-logfile", "-"]

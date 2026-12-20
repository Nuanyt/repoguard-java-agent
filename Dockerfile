# syntax=docker/dockerfile:1.7
# RepoGuard MVP image: multi-stage build, slim runtime, non-root UID 10001.
# No .env or secret files are copied into the image; pass configuration at
# runtime via environment variables / --env-file and mount /app/.repoguard.

FROM python:3.13-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1
WORKDIR /build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --upgrade pip setuptools wheel \
    && pip install --no-cache-dir .


FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH="/app/src" \
    HOME="/app" \
    REPOGUARD_API_HOST="0.0.0.0" \
    REPOGUARD_DB_PATH="/app/.repoguard/repoguard.db"

WORKDIR /app

RUN mkdir -p /app/.repoguard \
    && chown -R 10001:10001 /app

COPY --from=builder /opt/venv /opt/venv
COPY --from=builder --chown=10001:10001 /build/src ./src
COPY --chown=10001:10001 prompts ./prompts
COPY --chown=10001:10001 schemas ./schemas

# Runtime dependencies are inherited from the builder; running as numeric
# non-root avoids relying on extra user-management packages in the slim image.
USER 10001:10001

EXPOSE 8000
VOLUME ["/app/.repoguard"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)" || exit 1

# Non-localhost binds require REPOGUARD_API_KEY (sent by clients as X-API-Key).
CMD ["repoguard", "serve", "--host", "0.0.0.0", "--port", "8000"]

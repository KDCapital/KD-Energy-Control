# syntax=docker/dockerfile:1.7
# KD Energy Control — multi-stage, non-root, multi-arch (amd64/aarch64).
FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Alleen metadata en lockfile: dependencylaag blijft cachebaar.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY hems ./hems
COPY web ./web
RUN uv sync --frozen --no-dev --no-editable

# ---------------------------------------------------------------------------
FROM python:3.12-slim AS runtime

RUN apt-get update \
    && apt-get install --no-install-recommends -y tini curl util-linux \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1000 hems \
    && useradd --system --uid 1000 --gid hems --create-home --home-dir /home/hems hems \
    && mkdir -p /data /app \
    && chown -R hems:hems /data /app

WORKDIR /app
COPY --from=builder --chown=hems:hems /app /app
COPY --chown=hems:hems docker/entrypoint.sh /usr/local/bin/hems-entrypoint
RUN chmod 0755 /usr/local/bin/hems-entrypoint

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HEMS_DATA_DIR=/data \
    HEMS_HOST=0.0.0.0 \
    HEMS_PORT=8099 \
    HEMS_WEB_DIR=/app/web \
    HEMS_LOG_LEVEL=INFO

EXPOSE 8099 9000
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${HEMS_PORT}/api/health" >/dev/null || exit 1

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/hems-entrypoint"]
CMD ["hems"]

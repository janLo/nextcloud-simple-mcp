# syntax=docker/dockerfile:1

FROM python:3.12-slim AS base

# uv for fast, reproducible installs from the lockfile.
COPY --from=ghcr.io/astral-sh/uv:0.7 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# Install dependencies first (cached layer), without the project itself.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --no-dev

# Now copy source and install the project.
COPY src ./src
COPY README.md LICENSE ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

# Run as a non-root user. /data is where the token store's SQLite file lives
# (mounted as a named volume in compose) — own it now so a fresh volume
# inherits the right permissions on its first mount.
RUN useradd --system --uid 10001 ncmcp \
    && mkdir -p /data \
    && chown ncmcp:ncmcp /data
VOLUME /data
USER ncmcp

EXPOSE 8000

# Container listens on all interfaces *inside* the container; compose maps it to
# 127.0.0.1 on the host so it is only reachable via the reverse proxy.
ENV NCMCP_HOST=0.0.0.0 \
    NCMCP_PORT=8000

CMD ["ncmcp"]

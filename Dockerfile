FROM python:3.12-slim

# Some platforms build PyDI's transitive phik dependency from source.
RUN apt-get update && apt-get install -y --no-install-recommends g++ git && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.12.18 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv

WORKDIR /app
# dependencies first, so code changes do not reinstall them
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
# the project itself is installed editable: at runtime the repo is mounted at /app (see compose.yaml),
# so code changes need no rebuild, only "Reload definitions" in the UI
COPY src ./src
RUN uv sync --frozen --no-dev

ENV PATH=/opt/venv/bin:$PATH WDI_DATA=/app/data DAGSTER_HOME=/app/dagster HOME=/tmp PYTHONUNBUFFERED=1 \
    GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0=*
EXPOSE 3000
CMD ["dagster-webserver", "-h", "0.0.0.0", "-p", "3000", "-w", "/app/dagster/workspace.yaml"]

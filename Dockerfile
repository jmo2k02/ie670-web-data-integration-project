FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.12.18 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv

WORKDIR /app
# dependencies first, so code changes do not reinstall them
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY config.example.yaml ./
COPY src ./src
RUN uv sync --frozen --no-dev

ENV PATH=/opt/venv/bin:$PATH WDI_DATA=/app/data WDI_CONFIG=/app/config.yaml HOME=/tmp PYTHONUNBUFFERED=1
ENTRYPOINT ["wdi-pipeline"]

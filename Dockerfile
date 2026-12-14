FROM python:3.11-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_LINK_MODE=copy

COPY pyproject.toml ./
COPY packages ./packages
COPY apps ./apps

RUN uv venv /app/.venv \
    && uv pip install --python /app/.venv/bin/python --no-cache \
        -e packages/core \
        -e packages/rules \
        -e packages/risk \
        -e packages/connectors \
        -e packages/llm \
        -e packages/repo \
        -e packages/executors \
        -e packages/rag \
        -e packages/pipeline \
        -e apps/api


FROM python:3.11-slim AS runtime

WORKDIR /app

RUN useradd --create-home --shell /bin/bash appuser \
    && mkdir -p /app/data/reports \
    && chown -R appuser:appuser /app

COPY --from=builder --chown=appuser:appuser /app/.venv /app/.venv
COPY --chown=appuser:appuser packages ./packages
COPY --chown=appuser:appuser apps ./apps
COPY --chown=appuser:appuser data ./data
COPY --chown=appuser:appuser infra/db ./infra/db
COPY --chown=appuser:appuser scripts ./scripts

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

USER appuser
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]

CMD ["uvicorn", "asda_api.main:app", "--host", "0.0.0.0", "--port", "8000"]

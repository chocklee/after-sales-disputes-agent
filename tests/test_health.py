"""人工工作台健康检查与就绪探针单元测试（无需外部 Postgres）。"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
from asda_api.main import create_app

from tests.fakes import FakePorts


class _HealthySessionCtx:
    async def __aenter__(self) -> Any:
        session = MagicMock()
        session.execute = AsyncMock(return_value=1)
        return session

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


class _FailingSessionCtx:
    async def __aenter__(self) -> Any:
        raise RuntimeError("db connection refused")

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


def test_healthz_and_readyz_healthy() -> None:
    app = create_app(
        session_factory=lambda: _HealthySessionCtx(),
        ports=FakePorts(),
        executor=MagicMock(),
    )

    async def _run() -> tuple[httpx.Response, httpx.Response]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            return await client.get("/healthz"), await client.get("/readyz")

    health, ready = asyncio.run(_run())
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready", "checks": {"database": "ok"}}


def test_readyz_returns_503_when_db_unhealthy() -> None:
    app = create_app(
        session_factory=lambda: _FailingSessionCtx(),
        ports=FakePorts(),
        executor=MagicMock(),
    )

    async def _run() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            return await client.get("/readyz")

    ready = asyncio.run(_run())
    assert ready.status_code == 503
    body = ready.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["database"] == "unavailable"

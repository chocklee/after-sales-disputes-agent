"""FastAPI 服务：人工工作台后端（IMPLEMENTATION.md §7 API 设计）。

依赖注入：create_app(session_factory, ports) —— 测试注入替身，生产注入真实依赖。
启动：uvicorn asda_api.main:app --port 8000（app = 默认依赖的应用实例）
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from asda_core.config import get_settings
from asda_pipeline.templates import TemplateStore
from asda_repo import CaseRepository, create_engine, create_session_factory
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text


def create_app(
    *,
    session_factory: Any,
    ports: Any,
    templates: TemplateStore | None = None,
    executor: Any = None,
    engine: Any = None,
) -> FastAPI:
    """应用工厂。session_factory：asyncio sessionmaker；ports：渠道端口（EvidencePorts）。

    executor：统一动作执行器（幂等 + actions 落库）；默认用 Pg ActionRepository。
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        if engine is not None:
            await engine.dispose()

    app = FastAPI(title="ASDA 售后纠纷 Agent — 人工工作台 API", version="0.1.0", lifespan=lifespan)
    static_dir = Path(__file__).resolve().parents[2] / "static"
    if static_dir.exists():
        # 静态工作台（API 路由优先，mount 放最后）
        app.mount("/static", StaticFiles(directory=static_dir), name="static")

        @app.get("/", include_in_schema=False)
        async def workbench():
            return FileResponse(static_dir / "index.html")
    templates = templates or TemplateStore(get_settings().templates_dir)
    app.state.repo = CaseRepository(session_factory)
    app.state.ports = ports
    app.state.templates = templates
    if executor is None:
        from asda_executors import Executor
        from asda_repo import ActionRepository

        executor = Executor(ports=ports, action_repo=ActionRepository(session_factory), templates=templates)
    app.state.executor = executor

    from asda_api.routes.cases import router as cases_router

    app.include_router(cases_router)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        """就绪探针：校验数据库连接池可用性。"""

        async def _ping_db() -> None:
            async with session_factory() as session:
                await session.execute(text("SELECT 1"))

        try:
            await asyncio.wait_for(_ping_db(), timeout=2.0)
            return JSONResponse(status_code=200, content={"status": "ready", "checks": {"database": "ok"}})
        except Exception as e:
            logging.getLogger(__name__).warning("readyz db check failed: %s", e)
            return JSONResponse(
                status_code=503,
                content={"status": "not_ready", "checks": {"database": "unavailable"}},
            )

    return app


def create_default_app() -> FastAPI:
    """本地/生产启动：真实依赖（DB + mock connector；mock 服务器需 make mock）。"""
    settings = get_settings()
    engine = create_engine(settings.database_url)
    session_factory = create_session_factory(engine)

    from asda_connectors import MockSpApiConnector

    ports = MockSpApiConnector(base_url=settings.mock_base_url)
    return create_app(session_factory=session_factory, ports=ports, engine=engine)


app = create_default_app()

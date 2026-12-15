"""FastAPI 服务：人工工作台后端（IMPLEMENTATION.md §7 API 设计）。

依赖注入：create_app(session_factory, ports) —— 测试注入替身，生产注入真实依赖。
启动：uvicorn asda_api.main:app --port 8000（app = 默认依赖的应用实例）
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from asda_core import metrics, request_id_var
from asda_core.config import Settings, get_settings
from asda_core.logging import setup_logging
from asda_pipeline.templates import TemplateStore
from asda_repo import CaseRepository, WeeklyReportRepository, create_engine, create_session_factory
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text


def create_app(
    *,
    session_factory: Any,
    ports: Any,
    templates: TemplateStore | None = None,
    executor: Any = None,
    engine: Any = None,
    settings: Settings | None = None,
) -> FastAPI:
    """应用工厂。session_factory：asyncio sessionmaker；ports：渠道端口（EvidencePorts）。

    executor：统一动作执行器（幂等 + actions 落库）；默认用 Pg ActionRepository。
    """
    settings = settings or get_settings()
    setup_logging(settings.log_level, log_format=settings.log_format)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        if engine is not None:
            await engine.dispose()

    app = FastAPI(title="ASDA 售后纠纷 Agent — 人工工作台 API", version="0.1.0", lifespan=lifespan)

    @app.middleware("http")
    async def _request_context_middleware(request: Request, call_next: Any) -> Any:
        req_id = request.headers.get("X-Request-ID") or uuid4().hex[:12]
        token = request_id_var.set(req_id)
        start = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = req_id
            return response
        finally:
            metrics.inc_http(request.method, request.url.path, status_code, time.perf_counter() - start)
            request_id_var.reset(token)

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_origins),
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    static_dir = Path(__file__).resolve().parents[2] / "static"
    if static_dir.exists():
        # 静态工作台（API 路由优先，mount 放最后）
        app.mount("/static", StaticFiles(directory=static_dir), name="static")

        @app.get("/", include_in_schema=False)
        async def workbench():
            return FileResponse(static_dir / "index.html")
    templates = templates or TemplateStore(settings.templates_dir)
    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.repo = CaseRepository(session_factory)
    app.state.report_repo = WeeklyReportRepository(session_factory)
    app.state.ports = ports
    app.state.templates = templates
    if executor is None:
        from asda_executors import Executor
        from asda_repo import ActionRepository

        executor = Executor(ports=ports, action_repo=ActionRepository(session_factory), templates=templates)
    app.state.executor = executor

    from asda_api.routes.cases import router as cases_router
    from asda_api.routes.reports import router as reports_router

    app.include_router(cases_router)
    app.include_router(reports_router)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/metrics", include_in_schema=False)
    async def prometheus_metrics() -> PlainTextResponse:
        return PlainTextResponse(
            metrics.render_prometheus(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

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

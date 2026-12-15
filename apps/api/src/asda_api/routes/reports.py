"""运营周报路由：实时生成 / 持久化快照 / 历史查询。"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from asda_repo import WeeklyReportRepository, build_weekly_report, render_csv, render_markdown
from fastapi import APIRouter, HTTPException, Request, Response

from asda_api.auth import CurrentUser, enforce_store_access

router = APIRouter(prefix="/api/v1/reports", tags=["reports"])


@router.get("/weekly")
async def get_weekly_report(
    request: Request,
    user: CurrentUser,
    week_end: date | None = None,
    format: Literal["json", "markdown", "csv"] = "json",
    save: bool = False,
    store_code: str = "us-main",
) -> Any:
    """生成指定结束日期的运营周报，支持 json/markdown/csv 与可选快照落库。"""
    enforce_store_access(user, store_code)
    session_factory = request.app.state.session_factory
    report = await build_weekly_report(session_factory, week_end=week_end)

    if save:
        report_repo: WeeklyReportRepository = request.app.state.report_repo
        await report_repo.save(store_code, report)

    if format == "markdown":
        return Response(content=render_markdown(report), media_type="text/markdown; charset=utf-8")
    if format == "csv":
        return Response(
            content=render_csv(report),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="weekly_report_{report.week_end.isoformat()}.csv"'},
        )
    return {"report": report.to_dict()}


@router.get("/weekly/history")
async def list_weekly_reports(
    request: Request,
    user: CurrentUser,
    store_code: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """查询历史周报快照。"""
    effective_store = store_code
    if user.store_id != "*":
        if store_code is not None and store_code != user.store_id:
            raise HTTPException(status_code=403, detail=f"无权访问店铺 {store_code} 的历史周报")
        effective_store = user.store_id

    report_repo: WeeklyReportRepository = request.app.state.report_repo
    items = await report_repo.list(store_code=effective_store, limit=max(1, min(limit, 100)))
    return {"reports": items}

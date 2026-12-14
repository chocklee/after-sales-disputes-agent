"""case 路由：列表/详情/交接包/人工复核（IMPLEMENTATION.md §7.1）。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, Literal
from uuid import UUID

from asda_core.config import get_settings
from asda_core.enums import CaseStatus
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/v1/cases", tags=["cases"])


class ReviewRequest(BaseModel):
    """人工复核请求：confirmed 按建议执行；modified 按指定动作执行；rejected 不执行关闭。"""

    decision: Literal["confirmed", "modified", "rejected"]
    action: Literal["refund", "replacement", "reject", "investigate"] | None = None
    amount: float | None = Field(default=None, gt=0, description="modified/confirmed+refund 时覆盖退款金额")
    note: str | None = None
    reviewer: str = "human"


@asynccontextmanager
async def _noop_lock():
    yield


@router.get("")
async def list_cases(
    request: Request,
    status: str | None = None,
    risk_band: str | None = None,
    channel: str | None = None,
    platform: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """case 列表（人工工作台首页）。可按 status/risk_band/channel/platform 筛选。"""
    repo = request.app.state.repo
    status_enum: CaseStatus | None = None
    if status:
        try:
            status_enum = CaseStatus(status)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=f"无效的 status: {status}") from e
    cases = await repo.list(
        status=status_enum,
        risk_band=risk_band,
        channel=channel,
        platform=platform,
        limit=max(1, min(limit, 200)),
    )
    return {"cases": [c.model_dump(mode="json") for c in cases]}


@router.get("/{case_id}")
async def get_case(case_id: UUID, request: Request) -> dict[str, Any]:
    """case 详情（含证据链、判定、交接包）。"""
    repo = request.app.state.repo
    case = await repo.get(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="Case not found")
    return case.model_dump(mode="json")


@router.get("/{case_id}/handoff")
async def get_handoff(case_id: UUID, request: Request) -> dict[str, Any]:
    """交接包：转人工时给客服的完整上下文 + Agent 建议。"""
    repo = request.app.state.repo
    case = await repo.get(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="Case not found")
    return {"handoff": case.handoff or {}}


@router.post("/{case_id}/review")
async def review_case(case_id: UUID, req: ReviewRequest, request: Request) -> dict[str, Any]:
    """人工复核：确认/修改/拒绝。

    - confirmed: 按 Agent 建议执行动作（退款/补发/拒绝/调查），发送通知
    - modified:  按请求指定动作执行
    - rejected:  不执行，关闭 case 记录原因
    全部落 human_reviews + audit_logs（学习闭环数据源）。
    """
    repo = request.app.state.repo
    executor = request.app.state.executor
    lock_ctx = repo.lock_case(case_id) if hasattr(repo, "lock_case") else _noop_lock()

    async with lock_ctx:
        case = await repo.get(case_id)
        if case is None:
            raise HTTPException(status_code=404, detail="Case not found")
        if case.status not in (CaseStatus.AWAITING_HUMAN, CaseStatus.ESCALATED):
            raise HTTPException(status_code=409, detail=f"Case 状态 {case.status.value} 不可复核（仅 awaiting_human/escalated）")

        # 动作确定：显式 action > 交接包建议 > verdict 建议
        action = req.action
        if req.decision != "rejected" and action is None:
            action = case.handoff.get("suggested_action") or (case.verdict.suggested_action if case.verdict else None)

        executed: dict[str, Any] | None = None
        if req.decision in ("confirmed", "modified"):
            if action is None:
                raise HTTPException(status_code=422, detail="confirmed/modified 需要 action（或 case 有建议动作）")
            # 统一执行器：幂等键 + actions 落库 + 重试（actor=human）
            params: dict[str, Any] = {"order_number": case.order_number or ""}
            if action == "refund":
                amount = req.amount if req.amount is not None else case.handoff.get("suggested_amount")
                if amount is None or float(amount) <= 0:
                    raise HTTPException(status_code=422, detail="refund 需要正数 amount 或 handoff.suggested_amount")
                max_refund = get_settings().max_refund_per_case
                if float(amount) > max_refund:
                    raise HTTPException(
                        status_code=422,
                        detail=f"退款金额 {amount} 超过单笔上限 {max_refund}",
                    )
                params["amount"] = float(amount)
            elif action == "replacement":
                params["sku"] = case.handoff.get("suggested_sku")
                if not params["sku"]:
                    raise HTTPException(status_code=422, detail="replacement 需要 handoff.suggested_sku")
            result = await executor.execute(case, action, params=params, actor=req.reviewer)
            if result.status == "failed":
                raise HTTPException(status_code=502, detail=f"动作执行失败: {result.error}")
            executed = {
                "action": action,
                "status": result.status,
                "action_id": str(result.action_id),
                "payload": result.payload,
            }

        modified_payload = None
        if req.decision == "modified":
            modified_payload = {"action": action, "amount": req.amount, "note": req.note}

        try:
            updated = await repo.record_review_and_close(
                case,
                decision=req.decision,
                modified_payload=modified_payload,
                reviewer=req.reviewer,
                note=req.note,
            )
        except ValueError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        return {"case": updated.model_dump(mode="json"), "executed": executed}


"""case 路由：列表/详情/交接包/人工复核（IMPLEMENTATION.md §7.1）。"""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from asda_core.enums import CaseStatus
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/v1/cases", tags=["cases"])


class ReviewRequest(BaseModel):
    """人工复核请求：confirmed 按建议执行；modified 按指定动作执行；rejected 不执行关闭。"""

    decision: Literal["confirmed", "modified", "rejected"]
    action: Literal["refund", "replacement", "reject", "investigate"] | None = None
    amount: float | None = Field(default=None, description="modified/confirmed+refund 时覆盖退款金额")
    note: str | None = None
    reviewer: str = "human"


@router.get("")
async def list_cases(
    request: Request,
    status: str | None = None,
    risk_band: str | None = None,
    channel: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """case 列表（人工工作台首页）。可按 status/risk_band/channel 筛选。"""
    repo = request.app.state.repo
    cases = await repo.list(
        status=CaseStatus(status) if status else None,
        risk_band=risk_band,
        channel=channel,
        limit=min(limit, 200),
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
    ports = request.app.state.ports
    templates = request.app.state.templates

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
        executed = await _execute_action(ports, templates, case, action, req.amount)

    modified_payload = None
    if req.decision == "modified":
        modified_payload = {"action": action, "amount": req.amount, "note": req.note}

    updated = await repo.record_review_and_close(
        case,
        decision=req.decision,
        modified_payload=modified_payload,
        reviewer=req.reviewer,
        note=req.note,
    )
    return {"case": updated.model_dump(mode="json"), "executed": executed}


# ---------- 内部 ----------


async def _execute_action(ports: Any, templates: Any, case: Any, action: str, amount: float | None) -> dict[str, Any]:
    """按动作执行（复用通知邮件模板）。"""
    order_number = case.order_number or ""
    if not order_number:
        raise HTTPException(status_code=422, detail="Case 无订单号，无法执行渠道动作")

    if action == "refund":
        amt = amount or case.handoff.get("suggested_amount")
        if not amt:
            raise HTTPException(status_code=422, detail="refund 需要 amount 或 handoff.suggested_amount")
        result = await ports.refund(order_number, float(amt))
        await ports.send_message(order_number, templates.render("refund", order_number=order_number))
        return {"action": "refund", "amount": amt, "result": result}

    if action == "replacement":
        sku = case.handoff.get("suggested_sku")
        if not sku:
            raise HTTPException(status_code=422, detail="replacement 需要 handoff.suggested_sku")
        result = await ports.replacement(order_number, sku)
        tracking = result.get("new_tracking_number", "")
        await ports.send_message(
            order_number, templates.render("replacement", order_number=order_number, tracking_number=tracking)
        )
        return {"action": "replacement", "result": result}

    if action == "reject":
        await ports.send_message(order_number, templates.render("reject"))
        return {"action": "reject"}

    if action == "investigate":
        await ports.send_message(order_number, templates.render("investigate"))
        return {"action": "investigate"}

    raise HTTPException(status_code=422, detail=f"未知动作: {action}")

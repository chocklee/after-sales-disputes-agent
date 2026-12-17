"""case 路由：列表/详情/交接包/人工复核（IMPLEMENTATION.md §7.1）。"""

from __future__ import annotations

import mimetypes
from contextlib import asynccontextmanager
from typing import Any, Literal
from uuid import UUID

from asda_core import audit_log
from asda_core.config import get_settings
from asda_core.enums import CaseStatus
from asda_pipeline import build_a2z_defense_letter
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from asda_api.auth import CurrentUser, OperatorUser, enforce_store_access

router = APIRouter(prefix="/api/v1/cases", tags=["cases"])


class ReviewRequest(BaseModel):
    """人工复核请求：confirmed 按建议执行；modified 按指定动作执行；rejected 不执行关闭。"""

    decision: Literal["confirmed", "modified", "rejected"]
    action: Literal["refund", "partial_refund", "replacement", "reject", "investigate"] | None = None
    amount: float | None = Field(default=None, gt=0, description="modified/confirmed+refund 时覆盖退款金额")
    note: str | None = None
    reviewer: str = "human"


class A2ZDefenseRequest(BaseModel):
    """A-to-z 申诉函草拟或提交请求。"""

    content: str | None = None
    dry_run: bool = False
    reviewer: str = "human"


@asynccontextmanager
async def _noop_lock():
    yield


@router.get("")
async def list_cases(
    request: Request,
    user: CurrentUser,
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
    if user.store_id != "*":
        cases = [c for c in cases if c.store_id == user.store_id]
    return {"cases": [c.model_dump(mode="json") for c in cases]}


@router.get("/{case_id}")
async def get_case(
    case_id: UUID,
    request: Request,
    user: CurrentUser,
) -> dict[str, Any]:
    """case 详情（含证据链、判定、交接包）。"""
    repo = request.app.state.repo
    case = await repo.get(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="Case not found")
    enforce_store_access(user, case.store_id)
    return case.model_dump(mode="json")


def _case_has_attachment_uri(case: Any, uri: str) -> bool:
    for ev in getattr(case, "evidence", None) or []:
        payload = getattr(ev, "payload", None)
        if not isinstance(payload, dict):
            continue
        if payload.get("image_ref") == uri:
            return True
        attachments = payload.get("attachments")
        if isinstance(attachments, list):
            for att in attachments:
                if isinstance(att, dict) and any(att.get(k) == uri for k in ("uri", "ref", "url")):
                    return True
    return False


@router.get("/{case_id}/attachment")
async def get_case_attachment(
    case_id: UUID,
    request: Request,
    user: CurrentUser,
    uri: str = Query(..., min_length=1),
) -> Response:
    """代理读取当前工单证据链引用的图片/附件（需认证且校验证据归属）。"""
    repo = request.app.state.repo
    case = await repo.get(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="Case not found")
    enforce_store_access(user, case.store_id)

    if not _case_has_attachment_uri(case, uri):
        raise HTTPException(status_code=404, detail="Attachment not referenced by case")

    ports = getattr(request.app.state, "ports", None)
    if ports is None or not hasattr(ports, "get_attachment"):
        raise HTTPException(status_code=404, detail="Attachment store unavailable")

    raw = await ports.get_attachment(uri)
    if raw is None:
        raise HTTPException(status_code=404, detail="Attachment not found")

    media_type, _ = mimetypes.guess_type(uri)
    return Response(
        content=raw,
        media_type=media_type or "application/octet-stream",
        headers={"Cache-Control": "private, max-age=300"},
    )


@router.get("/{case_id}/handoff")
async def get_handoff(
    case_id: UUID,
    request: Request,
    user: CurrentUser,
) -> dict[str, Any]:
    """交接包：转人工时给客服的完整上下文 + Agent 建议。"""
    repo = request.app.state.repo
    case = await repo.get(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="Case not found")
    enforce_store_access(user, case.store_id)
    return {"handoff": case.handoff or {}}


@router.post("/{case_id}/review")
async def review_case(
    case_id: UUID,
    req: ReviewRequest,
    request: Request,
    user: OperatorUser,
) -> dict[str, Any]:
    """人工复核：确认/修改/拒绝（支持高额退款双主管复核）。

    - confirmed: 按 Agent 建议执行动作（退款/部分退款/补发/拒绝/调查），发送通知
    - modified:  按请求指定动作执行
    - rejected:  不执行，关闭 case 记录原因
    全部落 human_reviews + audit_logs（学习闭环数据源）。
    """
    repo = request.app.state.repo
    executor = request.app.state.executor
    settings = getattr(request.app.state, "settings", None) or get_settings()
    actor = user.user_id if settings.auth_enabled else req.reviewer
    lock_ctx = repo.lock_case(case_id) if hasattr(repo, "lock_case") else _noop_lock()

    async with lock_ctx:
        case = await repo.get(case_id)
        if case is None:
            raise HTTPException(status_code=404, detail="Case not found")
        enforce_store_access(user, case.store_id)
        if case.status not in (CaseStatus.AWAITING_HUMAN, CaseStatus.ESCALATED):
            raise HTTPException(status_code=409, detail=f"Case 状态 {case.status.value} 不可复核（仅 awaiting_human/escalated）")

        raw_pending = (case.handoff or {}).get("pending_approval")
        pending: dict[str, Any] | None = raw_pending if isinstance(raw_pending, dict) else None

        # 动作确定：显式 action > 待二次确认动作 > 交接包建议 > verdict 建议
        action = req.action
        if req.decision != "rejected" and action is None:
            action = (
                (pending.get("action") if pending is not None else None)
                or (case.handoff or {}).get("suggested_action")
                or (case.verdict.suggested_action if case.verdict else None)
            )

        executed: dict[str, Any] | None = None
        if req.decision in ("confirmed", "modified"):
            if action is None:
                raise HTTPException(status_code=422, detail="confirmed/modified 需要 action（或 case 有建议动作）")
            # 统一执行器：幂等键 + actions 落库 + 重试（actor=human）
            params: dict[str, Any] = {"order_number": case.order_number or ""}
            refund_amount: float | None = None
            if action in ("refund", "partial_refund"):
                raw_amount = (
                    req.amount
                    if req.amount is not None
                    else (
                        pending.get("amount")
                        if pending is not None and pending.get("amount") is not None
                        else (case.handoff or {}).get("suggested_amount")
                    )
                )
                if raw_amount is None or float(raw_amount) <= 0:
                    raise HTTPException(status_code=422, detail=f"{action} 需要正数 amount 或 handoff.suggested_amount")
                refund_amount = float(raw_amount)
                if refund_amount > settings.max_refund_per_case:
                    raise HTTPException(
                        status_code=422,
                        detail=f"退款金额 {refund_amount} 超过单笔上限 {settings.max_refund_per_case}",
                    )
                params["amount"] = refund_amount
            elif action == "replacement":
                params["sku"] = (case.handoff or {}).get("suggested_sku")
                if not params["sku"]:
                    raise HTTPException(status_code=422, detail="replacement 需要 handoff.suggested_sku")

            # 高额退款双主管复核
            if (
                settings.dual_approval_enabled
                and action in ("refund", "partial_refund")
                and refund_amount is not None
                and refund_amount >= settings.dual_approval_threshold
            ):
                if pending is None:
                    pending_approval = {
                        "action": action,
                        "amount": refund_amount,
                        "first_actor": actor,
                        "decision": req.decision,
                        "note": req.note,
                    }
                    updated_handoff = dict(case.handoff or {})
                    updated_handoff["pending_approval"] = pending_approval
                    updated_case = await repo.save_handoff(case.id, updated_handoff)
                    return {
                        "status": "pending_second_approval",
                        "case": (updated_case or case).model_dump(mode="json"),
                        "pending_approval": pending_approval,
                        "executed": None,
                    }
                if settings.auth_enabled and user.role not in ("supervisor", "admin"):
                    raise HTTPException(status_code=403, detail="高额退款二次复核需要 supervisor 或 admin 角色")
                if actor == pending.get("first_actor"):
                    raise HTTPException(status_code=409, detail="高额退款二次复核必须由另一位复核人执行")

            result = await executor.execute(case, action, params=params, actor=actor)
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
                reviewer=actor,
                note=req.note,
            )
        except ValueError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        audit_log(
            action=f"case.review.{req.decision}",
            actor=actor,
            resource=f"case:{case.id}",
            outcome="success",
            detail={"executed_action": action, "store_id": case.store_id},
        )
        return {"case": updated.model_dump(mode="json"), "executed": executed}


@router.post("/{case_id}/a2z-defense")
async def submit_case_a2z_defense(
    case_id: UUID,
    req: A2ZDefenseRequest,
    request: Request,
    user: OperatorUser,
) -> dict[str, Any]:
    """生成或提交 A-to-z 申诉抗辩函。"""
    repo = request.app.state.repo
    executor = request.app.state.executor
    settings = getattr(request.app.state, "settings", None) or get_settings()
    case = await repo.get(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="Case not found")
    enforce_store_access(user, case.store_id)

    draft = req.content or build_a2z_defense_letter(case)
    if req.dry_run:
        return {"case_id": str(case.id), "dry_run": True, "draft": draft, "executed": None}

    actor = user.user_id if settings.auth_enabled else req.reviewer
    claim_id = str((case.handoff or {}).get("claim_id") or case.channel_ref)
    result = await executor.execute(
        case,
        "a2z_defense",
        params={"claim_id": claim_id, "content": draft, "order_number": case.order_number or ""},
        actor=actor,
    )
    if result.status == "failed":
        audit_log(
            action="case.a2z_defense.submit",
            actor=actor,
            resource=f"case:{case.id}",
            outcome="failed",
            detail={"claim_id": claim_id, "error": result.error},
        )
        raise HTTPException(status_code=502, detail=f"A-to-z 申诉提交失败: {result.error}")
    audit_log(
        action="case.a2z_defense.submit",
        actor=actor,
        resource=f"case:{case.id}",
        outcome="success",
        detail={"claim_id": claim_id, "action_id": str(result.action_id)},
    )
    return {
        "case_id": str(case.id),
        "dry_run": False,
        "draft": draft,
        "executed": {
            "action": "a2z_defense",
            "status": result.status,
            "action_id": str(result.action_id),
            "payload": result.payload,
        },
    }


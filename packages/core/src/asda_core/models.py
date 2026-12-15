"""统一 Case 模型：多渠道归一化后的唯一事实源（IMPLEMENTATION.md §4.3）。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from asda_core.enums import CaseStatus, Channel, EvidenceType, IssueType, Liability, RiskBand
from asda_core.state_machine import transition as _transition


class PolicyCitation(BaseModel):
    """判定引用的政策条款（无引用不自动动作的铁律）。"""

    policy_id: str
    chunk_id: str | None = None
    relevance: str = ""
    content: str = ""  # 条款原文（裁决时从政策库补齐，前端直接展示）


class Verdict(BaseModel):
    """裁决器输出（规则层或 LLM 层），JSON Schema 强约束。"""

    issue_type: IssueType
    liability: Liability
    confidence: float = Field(ge=0.0, le=1.0)
    policy_citations: list[PolicyCitation] = Field(default_factory=list)
    suggested_action: Literal[
        "replacement",
        "refund",
        "partial_refund",
        "reject",
        "investigate",
        "escalate",
        "a2z_defense",
    ] = "escalate"
    needs_human: bool = True
    reason_en: str = ""
    reason_zh: str = ""
    source: Literal["rule", "llm"] = "llm"


class EvidenceItem(BaseModel):
    """证据链条目：判定只认 evidence 表里的东西。"""

    id: UUID = Field(default_factory=uuid4)
    evidence_type: EvidenceType
    payload: dict[str, Any]
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class Case(BaseModel):
    """统一 Case。状态迁移必须经过状态机（IllegalTransitionError 拦截非法迁移）。"""

    id: UUID = Field(default_factory=uuid4)
    case_no: str | None = None
    store_id: str
    channel: Channel
    channel_ref: str  # 幂等去重键：store_id + channel + channel_ref
    order_id: UUID | None = None
    order_number: str | None = None  # 平台订单号（如 113-1234567-8901234）
    platform: str | None = None  # 电商平台（amazon/ebay/shopee/...，来自订单快照）
    customer_id: UUID | None = None
    issue_type: IssueType | None = None
    liability: Liability | None = None
    status: CaseStatus = CaseStatus.OPEN
    risk_score: float | None = None
    risk_band: RiskBand | None = None
    verdict: Verdict | None = None
    evidence: list[EvidenceItem] = Field(default_factory=list)
    handoff: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    closed_at: datetime | None = None

    def transition(self, new_status: CaseStatus) -> None:
        """状态机迁移；非法迁移抛 IllegalTransitionError。"""
        _transition(self.status, new_status)
        self.status = new_status
        self.updated_at = datetime.now(UTC)
        if new_status == CaseStatus.CLOSED:
            self.closed_at = datetime.now(UTC)

    def add_evidence(self, evidence_type: EvidenceType, payload: dict[str, Any]) -> None:
        self.evidence.append(EvidenceItem(evidence_type=evidence_type, payload=payload))
        self.updated_at = datetime.now(UTC)

"""证据组装与证据充分度评分（IMPLEMENTATION.md §6.3 / §6.5 evidence 因子）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from asda_rules.logistics import LogisticsAnalysis
from pydantic import BaseModel, Field


class ImageAnalysis(BaseModel):
    """图片分析结果（LLM 多模态输出，与 IMPLEMENTATION.md §6.3 对齐）。"""

    image_ref: str
    has_damage: bool = False
    damage_type: str | None = None
    damage_severity: str | None = None
    package_damage_visible: bool = False
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)
    summary_en: str = ""


class EvidenceBundle(BaseModel):
    """流水线证据集：判定只认这里的证据（IMPLEMENTATION.md §6.3）。"""

    order: dict[str, Any] | None = None
    logistics: LogisticsAnalysis | None = None
    tracking: dict[str, Any] | None = None  # 原始轨迹（carrier + events 全量），供审计/交接包
    images: list[ImageAnalysis] = Field(default_factory=list)
    messages: list[dict[str, Any]] = Field(default_factory=list)
    buyer_profile: dict[str, Any] | None = None
    signals: dict[str, Any] = Field(default_factory=dict)  # 意图信号（正则快路径 + LLM 兜底）


def compute_evidence_score(bundle: EvidenceBundle) -> float:
    """证据充分度 0~1：订单快照 + 物流轨迹/签收证明 + 图片置信度。"""
    score = 0.0
    if bundle.order:
        score += 0.2
    if bundle.logistics and bundle.logistics.has_external_tracking:
        score += 0.3
        proof = bundle.logistics.delivery_proof
        if bundle.logistics.delivered and (proof.signature or proof.address or proof.photo):
            score += 0.2
    if bundle.images:
        best = max(i.confidence for i in bundle.images)
        if best >= 0.6:
            score += 0.3
    return min(score, 1.0)


def damage_report_delay_days(messages: list[dict[str, Any]], delivered_at: datetime | None) -> int | None:
    """签收后多少天报破损（> grace days → 证据置信度下调信号）。

    消息时间取 sent_at 或 received_at（事件 schema 两者均可）。
    """
    if not delivered_at:
        return None
    first_msg = messages[0] if messages else None
    if not first_msg:
        return None
    sent_at = first_msg.get("sent_at") or first_msg.get("received_at")
    if not sent_at:
        return None
    try:
        msg_time = datetime.fromisoformat(str(sent_at).replace("Z", "+00:00"))
    except ValueError:
        return None
    days = (msg_time - delivered_at).days
    return max(days, 0)

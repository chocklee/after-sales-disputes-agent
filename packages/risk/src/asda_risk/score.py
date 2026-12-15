"""风险评分与分流闸门（IMPLEMENTATION.md §6.5）。

评分 = 加权组合（金额/买家风险/证据充分度/政策置信度/情绪）；
硬闸门先于评分执行，命中任一闸门直接 red，不协商。
"""

from __future__ import annotations

from typing import Protocol

from asda_core.config import DEFAULT_RISK_WEIGHTS, Settings
from asda_core.enums import RiskBand

# 硬闸门条件（默认值可配置；G5 依赖 stores.config.manual_review_sku_list）


class BuyerProfile(Protocol):
    a2z_count_90d: int
    refund_rate_90d: float


def _amount_score(amount: float, auto_refund_limit: float) -> float:
    if amount <= 0:
        return 0.0
    return min(amount / auto_refund_limit, 1.0)


DEFAULT_BUYER_WEIGHTS = {"a2z": 0.6, "refund": 0.4}


def _buyer_score(profile: BuyerProfile | None, weights: dict[str, float] | None = None) -> float:
    if profile is None:
        return 0.2  # 画像缺失：中性偏低（冷启动期由其他因子兜底）
    w = weights or DEFAULT_BUYER_WEIGHTS
    a2z_count = int(getattr(profile, "a2z_count_90d", 0) or 0)
    refund_rate = float(getattr(profile, "refund_rate_90d", 0.0) or 0.0)
    a2z = min(a2z_count / 3, 1.0)
    refund = min(refund_rate / 0.3, 1.0)
    return min(w["a2z"] * a2z + w["refund"] * refund, 1.0)


def hard_gates(
    *,
    amount: float,
    auto_refund_limit: float,
    buyer: BuyerProfile | None,
    evidence_score: float,
    verdict_confidence: float,
    has_policy_citation: bool,
    sku_in_manual_review: bool,
    max_refund_per_case: float | None = None,
    daily_refund_total: float = 0.0,
    daily_refund_limit: float | None = None,
    g2_a2z_count: int = 2,
    g2_refund_rate: float = 0.30,
    g2_cases_7d: int = 2,
    g3_evidence_min: float = 0.4,
    g4_confidence_min: float = 0.6,
) -> list[str]:
    """返回命中的闸门列表（G1..G5 + G1_DAILY）；空列表 = 无闸门命中。阈值可配置（ASDA_GATE_*）。"""
    gates: list[str] = []
    if amount > auto_refund_limit or (max_refund_per_case is not None and amount > max_refund_per_case):
        gates.append("G1")
    if daily_refund_limit is not None and amount > 0 and (daily_refund_total + amount) > daily_refund_limit:
        gates.append("G1_DAILY")
    if buyer is not None and (
        int(getattr(buyer, "a2z_count_90d", 0) or 0) >= g2_a2z_count
        or float(getattr(buyer, "refund_rate_90d", 0.0) or 0.0) > g2_refund_rate
        or int(getattr(buyer, "cases_7d", 0) or 0) >= g2_cases_7d
        or bool(getattr(buyer, "bad_review_flag", False))
    ):
        gates.append("G2")
    if evidence_score < g3_evidence_min:
        gates.append("G3")
    if not has_policy_citation or verdict_confidence < g4_confidence_min:
        gates.append("G4")
    if sku_in_manual_review:
        gates.append("G5")
    return gates


def risk_score(
    *,
    amount: float,
    buyer: BuyerProfile | None,
    evidence_score: float,
    verdict_confidence: float,
    threatens_review: bool,
    auto_refund_limit: float,
    weights: dict[str, float] | None = None,
    buyer_weights: dict[str, float] | None = None,
) -> float:
    """加权评分，0~1。证据越弱分越高；威胁差评加满情绪项。"""
    w = weights or DEFAULT_RISK_WEIGHTS
    return (
        w["amount"] * _amount_score(amount, auto_refund_limit)
        + w["buyer"] * _buyer_score(buyer, buyer_weights)
        + w["evidence"] * (1.0 - min(max(evidence_score, 0.0), 1.0))
        + w["policy"] * (1.0 - min(max(verdict_confidence, 0.0), 1.0))
        + w["sentiment"] * (1.0 if threatens_review else 0.0)
    )


def decide_band(risk: float, gates: list[str], settings: Settings) -> tuple[RiskBand, list[str]]:
    """分流：硬闸门命中 → red；否则按阈值 green/yellow/red。返回 (档位, 命中的闸门)。"""
    if gates:
        return RiskBand.RED, gates
    if risk < settings.risk_green_threshold:
        return RiskBand.GREEN, gates
    if risk < settings.risk_yellow_threshold:
        return RiskBand.YELLOW, gates
    return RiskBand.RED, gates

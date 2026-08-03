"""规则引擎测试：物流异常识别 + 决策表全分支（覆盖 fixtures 覆盖矩阵）。"""

from datetime import UTC, datetime, timedelta

from asda_core.enums import IssueType, Liability
from asda_rules import RuleInput, TrackingEvent, adjudicate_by_rules, analyze_shipment

NOW = datetime(2025, 6, 10, 12, 0, tzinfo=UTC)


def ev(event_type: str, days_ago: int, **kw) -> TrackingEvent:
    return TrackingEvent(event_type=event_type, occurred_at=NOW - timedelta(days=days_ago), **kw)


# ---------- 物流异常 ----------

def test_stalled_7d_detected():
    analysis = analyze_shipment(
        [ev("picked_up", 14), ev("in_transit", 12)], now=NOW
    )
    assert any(a.type == "stalled_7d" for a in analysis.anomalies)
    assert not analysis.delivered


def test_normal_delivery_no_anomaly():
    analysis = analyze_shipment(
        [
            ev("picked_up", 3),
            ev("in_transit", 2),
            ev("delivered", 1, proof={"signature": "J. DOE", "address": "123 Main St"}),
        ],
        now=NOW,
    )
    assert analysis.delivered
    assert analysis.delivery_proof.signature == "J. DOE"
    assert analysis.anomalies == []


def test_late_damage_report_signal():
    analysis = analyze_shipment(
        [ev("picked_up", 20), ev("delivered", 12, proof={"signature": "R. SMITH"})],
        now=NOW,
        damage_report_delay_days=12,
    )
    assert any(a.type == "late_damage_report" and a.days_after_delivery == 12 for a in analysis.anomalies)


def test_fba_no_external_tracking():
    analysis = analyze_shipment([], now=NOW, has_external_tracking=False)
    assert not analysis.has_external_tracking


# ---------- 决策表 ----------

def test_r1_delivered_but_claimed_lost():
    analysis = analyze_shipment(
        [ev("picked_up", 10), ev("delivered", 2, proof={"signature": "A. LEE"})], now=NOW
    )
    verdict = adjudicate_by_rules(
        RuleInput(analysis, buyer_reports_lost=True)
    )
    assert verdict is not None
    assert verdict.liability == Liability.BUYER
    assert verdict.needs_human is True  # 争议 → 人工仲裁
    assert verdict.source == "rule"


def test_r2_stalled_lost_seller():
    analysis = analyze_shipment([ev("picked_up", 14), ev("in_transit", 12)], now=NOW)
    verdict = adjudicate_by_rules(RuleInput(analysis))
    assert verdict is not None
    assert verdict.issue_type == IssueType.LOST
    assert verdict.liability == Liability.SELLER
    assert verdict.suggested_action == "refund"


def test_r3_address_error_buyer():
    analysis = analyze_shipment(
        [
            ev("picked_up", 9),
            ev("exception", 6, proof={"reason": "Incorrect address provided by buyer"}),
        ],
        now=NOW,
    )
    verdict = adjudicate_by_rules(RuleInput(analysis, buyer_address_error=True))
    assert verdict is not None
    assert verdict.liability == Liability.BUYER
    assert verdict.suggested_action == "reject"


def test_r5_damaged_photo_seller():
    analysis = analyze_shipment(
        [ev("picked_up", 3), ev("delivered", 2, proof={"signature": "J. DOE"})], now=NOW
    )
    verdict = adjudicate_by_rules(RuleInput(analysis, damage_photo_evidence=True))
    assert verdict is not None
    assert verdict.issue_type == IssueType.DAMAGED
    assert verdict.liability == Liability.SELLER
    assert verdict.suggested_action == "replacement"


def test_fba_return_reason_damaged():
    analysis = analyze_shipment([], now=NOW, has_external_tracking=False)
    verdict = adjudicate_by_rules(
        RuleInput(analysis, fba_return_reason_code="DAMAGED")
    )
    assert verdict is not None
    assert verdict.liability == Liability.SELLER
    assert verdict.needs_human is True  # FBA 政策路径 → 人工确认


def test_no_rule_hit_returns_none():
    """规则未命中 → None，交 LLM 兜底。"""
    analysis = analyze_shipment(
        [ev("picked_up", 2), ev("delivered", 1, proof={"signature": "X"})], now=NOW
    )
    assert adjudicate_by_rules(RuleInput(analysis)) is None

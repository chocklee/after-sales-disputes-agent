"""风险评分与硬闸门测试（IMPLEMENTATION.md §6.5）。"""

from dataclasses import dataclass

from asda_core.config import get_settings
from asda_core.enums import RiskBand
from asda_risk import decide_band, hard_gates, risk_score


@dataclass
class FakeBuyer:
    a2z_count_90d: int
    refund_rate_90d: float


S = get_settings()


def test_g1_amount_gate():
    gates = hard_gates(amount=189.0, auto_refund_limit=100.0, buyer=None, evidence_score=0.9,
                       verdict_confidence=0.9, has_policy_citation=True, sku_in_manual_review=False)
    assert "G1" in gates


def test_g2_malicious_buyer_gate():
    gates = hard_gates(amount=20.0, auto_refund_limit=100.0,
                       buyer=FakeBuyer(a2z_count_90d=3, refund_rate_90d=0.35),
                       evidence_score=0.9, verdict_confidence=0.9,
                       has_policy_citation=True, sku_in_manual_review=False)
    assert "G2" in gates


def test_g3_no_evidence_gate():
    gates = hard_gates(amount=20.0, auto_refund_limit=100.0, buyer=None, evidence_score=0.2,
                       verdict_confidence=0.9, has_policy_citation=True, sku_in_manual_review=False)
    assert "G3" in gates


def test_g4_no_policy_citation_gate():
    gates = hard_gates(amount=20.0, auto_refund_limit=100.0, buyer=None, evidence_score=0.9,
                       verdict_confidence=0.9, has_policy_citation=False, sku_in_manual_review=False)
    assert "G4" in gates


def test_gate_hits_force_red_band():
    band, gates = decide_band(risk=0.1, gates=["G1"], settings=S)
    assert band == RiskBand.RED
    assert gates == ["G1"]


def test_green_band_for_low_risk():
    risk = risk_score(amount=25.0, buyer=None, evidence_score=0.9, verdict_confidence=0.9,
                      threatens_review=False, auto_refund_limit=100.0)
    band, gates = decide_band(risk=risk, gates=[], settings=S)
    assert band == RiskBand.GREEN


def test_red_band_for_high_risk():
    risk = risk_score(amount=95.0, buyer=FakeBuyer(a2z_count_90d=1, refund_rate_90d=0.2),
                      evidence_score=0.3, verdict_confidence=0.5,
                      threatens_review=True, auto_refund_limit=100.0)
    band, _ = decide_band(risk=risk, gates=[], settings=S)
    assert band == RiskBand.RED


def test_threatens_review_pushes_score_up():
    base = risk_score(amount=25.0, buyer=None, evidence_score=0.9, verdict_confidence=0.9,
                      threatens_review=False, auto_refund_limit=100.0)
    threat = risk_score(amount=25.0, buyer=None, evidence_score=0.9, verdict_confidence=0.9,
                        threatens_review=True, auto_refund_limit=100.0)
    assert threat > base

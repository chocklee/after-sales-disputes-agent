"""状态机测试：合法迁移、非法迁移、Case 生命周期。"""

import pytest

from asda_core.enums import CaseStatus
from asda_core.models import Case
from asda_core.state_machine import IllegalTransitionError, can_transition, transition


def test_can_transition_open_to_evidence():
    assert can_transition(CaseStatus.OPEN, CaseStatus.EVIDENCE_COLLECTING)


def test_illegal_transition_raises():
    # closed 不可再迁移
    with pytest.raises(IllegalTransitionError):
        transition(CaseStatus.CLOSED, CaseStatus.OPEN)


def test_any_state_to_escalated_allowed():
    for s in CaseStatus:
        if s != CaseStatus.ESCALATED and s != CaseStatus.CLOSED:
            assert can_transition(s, CaseStatus.ESCALATED), f"{s} -> escalated"


def test_full_lifecycle_via_case_model():
    case = Case(store_id="us-main", channel="buyer_message", channel_ref="msg_1")
    assert case.status == CaseStatus.OPEN

    case.transition(CaseStatus.EVIDENCE_COLLECTING)
    case.transition(CaseStatus.ADJUDICATING)
    case.transition(CaseStatus.AUTO_EXECUTING)
    case.transition(CaseStatus.CLOSED)
    assert case.closed_at is not None

    # 关闭后禁止任何迁移
    with pytest.raises(IllegalTransitionError):
        case.transition(CaseStatus.OPEN)


def test_adjudicating_to_human_or_auto():
    assert can_transition(CaseStatus.ADJUDICATING, CaseStatus.AUTO_EXECUTING)
    assert can_transition(CaseStatus.ADJUDICATING, CaseStatus.AWAITING_HUMAN)

"""Case 状态机（IMPLEMENTATION.md §5）：迁移表 + 非法迁移拦截。"""

from __future__ import annotations

from asda_core.enums import CaseStatus


class IllegalTransitionError(ValueError):
    """状态机非法迁移。"""


# 允许的迁移表。任何未列出的迁移一律拒绝；
# "任意 → escalated" 由调用方显式调用（异常/时限超时降级路径）。
_ALLOWED: dict[CaseStatus, frozenset[CaseStatus]] = {
    CaseStatus.OPEN: frozenset({CaseStatus.EVIDENCE_COLLECTING, CaseStatus.ESCALATED}),
    CaseStatus.EVIDENCE_COLLECTING: frozenset({CaseStatus.ADJUDICATING, CaseStatus.ESCALATED}),
    CaseStatus.ADJUDICATING: frozenset(
        {CaseStatus.AUTO_EXECUTING, CaseStatus.AWAITING_HUMAN, CaseStatus.ESCALATED}
    ),
    CaseStatus.AUTO_EXECUTING: frozenset({CaseStatus.CLOSED, CaseStatus.AWAITING_HUMAN, CaseStatus.ESCALATED}),
    CaseStatus.AWAITING_HUMAN: frozenset({CaseStatus.CLOSED, CaseStatus.ESCALATED}),
    CaseStatus.ESCALATED: frozenset({CaseStatus.CLOSED}),
    CaseStatus.CLOSED: frozenset(),
}


def can_transition(current: CaseStatus, new_status: CaseStatus) -> bool:
    return new_status in _ALLOWED.get(current, frozenset())


def transition(current: CaseStatus, new_status: CaseStatus) -> CaseStatus:
    if not can_transition(current, new_status):
        raise IllegalTransitionError(f"Illegal case transition: {current.value} -> {new_status.value}")
    return new_status

"""领域枚举：渠道、问题类型、责任归属、Case 状态、风险档位、动作类型。

与 IMPLEMENTATION.md §4（DDL 枚举值）保持一致。
"""

from enum import StrEnum


class Channel(StrEnum):
    EMAIL = "email"
    BUYER_MESSAGE = "buyer_message"
    RETURN_REQUEST = "return_request"
    A2Z_CLAIM = "a2z_claim"


class IssueType(StrEnum):
    LOST = "lost"
    DAMAGED = "damaged"
    QUALITY = "quality"
    NOT_AS_DESCRIBED = "not_as_described"
    WRONG_ITEM = "wrong_item"
    OTHER = "other"


class Liability(StrEnum):
    BUYER = "buyer"
    SELLER = "seller"
    CARRIER = "carrier"
    UNDETERMINED = "undetermined"


class CaseStatus(StrEnum):
    OPEN = "open"
    EVIDENCE_COLLECTING = "evidence_collecting"
    ADJUDICATING = "adjudicating"
    AUTO_EXECUTING = "auto_executing"
    AWAITING_HUMAN = "awaiting_human"
    CLOSED = "closed"
    ESCALATED = "escalated"


class RiskBand(StrEnum):
    GREEN = "green"
    YELLOW = "yellow"
    RED = "red"


class ActionType(StrEnum):
    REFUND = "refund"
    PARTIAL_REFUND = "partial_refund"
    REPLACEMENT = "replacement"
    EMAIL = "email"
    A2Z_DEFENSE = "a2z_defense"
    REJECT_RETURN = "reject_return"


class ActionStatus(StrEnum):
    PENDING = "pending"
    SUCCESS = "success"
    FAILED = "failed"
    REVERTED = "reverted"


class EvidenceType(StrEnum):
    LOGISTICS_EVENT = "logistics_event"
    TRACKING_EVENTS = "tracking_events"  # 原始轨迹事件全量（审计/人工复核可回放）
    IMAGE_ANALYSIS = "image_analysis"
    POLICY_CITATION = "policy_citation"
    LLM_CALL = "llm_call"  # LLM/RAG 工具调用轨迹（判定依据审计）
    MESSAGE_TEXT = "message_text"
    ORDER_SNAPSHOT = "order_snapshot"
    SIGNAL_ANALYSIS = "signal_analysis"
    BUYER_PROFILE = "buyer_profile"

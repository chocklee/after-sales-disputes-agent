"""领域枚举：渠道、问题类型、责任归属、Case 状态、风险档位、动作类型。

与 IMPLEMENTATION.md §4（DDL 枚举值）保持一致。
"""

from enum import Enum


class Channel(str, Enum):
    EMAIL = "email"
    BUYER_MESSAGE = "buyer_message"
    RETURN_REQUEST = "return_request"
    A2Z_CLAIM = "a2z_claim"


class IssueType(str, Enum):
    LOST = "lost"
    DAMAGED = "damaged"
    QUALITY = "quality"
    NOT_AS_DESCRIBED = "not_as_described"
    WRONG_ITEM = "wrong_item"
    OTHER = "other"


class Liability(str, Enum):
    BUYER = "buyer"
    SELLER = "seller"
    CARRIER = "carrier"
    UNDETERMINED = "undetermined"


class CaseStatus(str, Enum):
    OPEN = "open"
    EVIDENCE_COLLECTING = "evidence_collecting"
    ADJUDICATING = "adjudicating"
    AUTO_EXECUTING = "auto_executing"
    AWAITING_HUMAN = "awaiting_human"
    CLOSED = "closed"
    ESCALATED = "escalated"


class RiskBand(str, Enum):
    GREEN = "green"
    YELLOW = "yellow"
    RED = "red"


class ActionType(str, Enum):
    REFUND = "refund"
    REPLACEMENT = "replacement"
    EMAIL = "email"
    A2Z_DEFENSE = "a2z_defense"
    REJECT_RETURN = "reject_return"


class ActionStatus(str, Enum):
    PENDING = "pending"
    SUCCESS = "success"
    FAILED = "failed"
    REVERTED = "reverted"


class EvidenceType(str, Enum):
    LOGISTICS_EVENT = "logistics_event"
    IMAGE_ANALYSIS = "image_analysis"
    POLICY_CITATION = "policy_citation"
    MESSAGE_TEXT = "message_text"
    ORDER_SNAPSHOT = "order_snapshot"

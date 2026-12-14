"""物流异常识别（纯规则，零 LLM 成本）——IMPLEMENTATION.md §6.3。

输入：归一化轨迹事件序列（tracking_events 表同构）。
输出：LogisticsAnalysis（异常列表 + 签收证据 + 运输时长）。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field

STALLED_THRESHOLD_DAYS = 7
NO_PICKUP_THRESHOLD_HOURS = 48
DAMAGE_REPORT_GRACE_DAYS = 3


class TrackingEvent(BaseModel):
    event_type: Literal["picked_up", "in_transit", "customs", "out_for_delivery", "delivered", "exception", "unknown"]
    occurred_at: datetime
    location: str | None = None
    proof: dict[str, str | bool] | None = None


class DeliveryProof(BaseModel):
    signature: str | None = None
    address: str | None = None
    photo: bool = False


class LogisticsAnomaly(BaseModel):
    type: Literal[
        "no_pickup_48h",
        "stalled_7d",
        "delivery_failed",
        "returned_to_sender",
        "delivered_but_claimed_lost",
        "late_damage_report",
    ]
    last_event_at: datetime | None = None
    location: str | None = None
    reason: str | None = None
    days_after_delivery: int | None = None


class LogisticsAnalysis(BaseModel):
    anomalies: list[LogisticsAnomaly] = Field(default_factory=list)
    delivered: bool = False
    delivered_at: datetime | None = None
    delivery_proof: DeliveryProof = Field(default_factory=DeliveryProof)
    time_in_transit_days: int | None = None
    has_external_tracking: bool = True  # False = FBA 订单（无外部轨迹，走政策路径）


def analyze_shipment(
    events: list[TrackingEvent],
    *,
    now: datetime | None = None,
    claimed_lost_after_delivery: bool = False,
    damage_report_delay_days: int | None = None,
    has_external_tracking: bool = True,
    stalled_threshold_days: int = STALLED_THRESHOLD_DAYS,
    no_pickup_threshold_hours: int = NO_PICKUP_THRESHOLD_HOURS,
    damage_report_grace_days: int = DAMAGE_REPORT_GRACE_DAYS,
) -> LogisticsAnalysis:
    """从轨迹事件序列识别物流异常。

    - claimed_lost_after_delivery: 已签收但买家声称未收到（R1 争议信号）
    - damage_report_delay_days: 签收后多少天才报破损（> grace days 则置信度下调信号）
    - stalled_threshold_days / no_pickup_threshold_hours: 阈值可配置（ASDA_LOGISTICS_*）
    """
    now = now or datetime.now(UTC)
    sorted_events = sorted(events, key=lambda e: e.occurred_at)
    anomalies: list[LogisticsAnomaly] = []

    delivered_event = next((e for e in sorted_events if e.event_type == "delivered"), None)
    delivered = delivered_event is not None
    delivered_at = delivered_event.occurred_at if delivered_event else None
    proof = DeliveryProof()
    if delivered_event and delivered_event.proof:
        sig_raw = delivered_event.proof.get("signature")
        addr_raw = delivered_event.proof.get("address")
        proof = DeliveryProof(
            signature=sig_raw if isinstance(sig_raw, str) else None,
            address=addr_raw if isinstance(addr_raw, str) else None,
            photo=bool(delivered_event.proof.get("photo")),
        )

    # 揽收超阈值无扫描：无任何事件，或首事件距今超阈值仍未揽收
    picked_up = any(e.event_type == "picked_up" for e in sorted_events)
    if not picked_up and not delivered:
        first = sorted_events[0].occurred_at if sorted_events else now - timedelta(hours=no_pickup_threshold_hours + 1)
        if (now - first) > timedelta(hours=no_pickup_threshold_hours):
            anomalies.append(LogisticsAnomaly(type="no_pickup_48h", last_event_at=sorted_events[-1].occurred_at if sorted_events else None))

    # 中途停滞超阈值且未妥投
    if not delivered and sorted_events:
        last = sorted_events[-1]
        if (now - last.occurred_at) > timedelta(days=stalled_threshold_days):
            anomalies.append(
                LogisticsAnomaly(type="stalled_7d", last_event_at=last.occurred_at, location=last.location)
            )

    # 派送失败 / 退回发件人
    failed = next((e for e in sorted_events if e.event_type == "exception"), None)
    if failed:
        reason = failed.proof.get("reason") if isinstance(failed.proof, dict) else None
        if reason and "incorrect address" in str(reason).lower():
            anomalies.append(LogisticsAnomaly(type="delivery_failed", last_event_at=failed.occurred_at, reason=str(reason)))
    if any(e.event_type == "exception" and e.proof and "returned" in str(e.proof.get("reason", "")).lower() for e in sorted_events):
        anomalies.append(LogisticsAnomaly(type="returned_to_sender", last_event_at=failed.occurred_at if failed else None))

    if delivered and claimed_lost_after_delivery:
        anomalies.append(LogisticsAnomaly(type="delivered_but_claimed_lost", last_event_at=delivered_at))

    if damage_report_delay_days is not None and damage_report_delay_days > damage_report_grace_days:
        anomalies.append(
            LogisticsAnomaly(
                type="late_damage_report", last_event_at=delivered_at, days_after_delivery=damage_report_delay_days
            )
        )

    time_in_transit = None
    if delivered and delivered_at is not None and sorted_events and sorted_events[0].event_type == "picked_up":
        time_in_transit = (delivered_at - sorted_events[0].occurred_at).days

    return LogisticsAnalysis(
        anomalies=anomalies,
        delivered=delivered,
        delivered_at=delivered_at,
        delivery_proof=proof,
        time_in_transit_days=time_in_transit,
        has_external_tracking=has_external_tracking,
    )

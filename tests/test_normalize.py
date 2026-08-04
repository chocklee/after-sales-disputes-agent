"""物流轨迹归一化测试：规则层（carrier/事件/时间）+ LLM 兜底（resolver）全流程。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from asda_rules.normalize import (
    normalize_carrier,
    normalize_event_type,
    normalize_tracking,
    parse_occurred_at,
)

RAW_USPS = {
    "order_number": "240123456790",
    "tracking_number": "9400111899223197000003",
    "carrier": "United States Postal Service",
    "status": "delivered",
    "events": [
        {"event_type": "Acceptance", "occurred_at": "06/01/2025 08:00", "location": "Jersey City, US"},
        {"event_type": "In Transit to Next Facility", "occurred_at": "06/02/2025 12:00", "location": "Avenel, US"},
        {"event_type": "Out for Delivery", "occurred_at": "06/03/2025 09:30", "location": "Brooklyn, US"},
        {"event_type": "Delivered, Front Desk/Reception", "occurred_at": "06/03/2025 14:20", "location": "Brooklyn, US",
         "proof": {"signature": "J. SMITH"}},
        {"event_type": "Notice Left (No Authorized Recipient Available)", "occurred_at": "06/04/2025 10:00", "location": "Brooklyn, US"},
    ],
}


def test_normalize_carrier_aliases():
    assert normalize_carrier("United States Postal Service") == "USPS"
    assert normalize_carrier("usps") == "USPS"
    assert normalize_carrier("云途") == "YANWEN"
    assert normalize_carrier("DHL Express") == "DHL"
    assert normalize_carrier("SomeNewCarrier") == "SOMENEWCARRIER"
    assert normalize_carrier(None) == "UNKNOWN"


def test_normalize_event_keywords():
    assert normalize_event_type("Acceptance") == "picked_up"
    assert normalize_event_type("In Transit to Next Facility") == "in_transit"
    assert normalize_event_type("Out for Delivery") == "out_for_delivery"
    assert normalize_event_type("Delivered, Front Desk/Reception") == "delivered"
    assert normalize_event_type("已签收") == "delivered"
    assert normalize_event_type("派送失败") == "exception"
    assert normalize_event_type("Returned to Sender") == "exception"
    # 规则表覆盖不了的 → unknown（交 LLM 兜底）
    assert normalize_event_type("Notice Left (No Authorized Recipient Available)") == "unknown"


def test_parse_occurred_at_formats():
    assert parse_occurred_at("06/01/2025 08:00") == datetime(2025, 6, 1, 8, 0, tzinfo=UTC)
    assert parse_occurred_at("2025-06-01T08:00:00Z") == datetime(2025, 6, 1, 8, 0, tzinfo=UTC)
    assert parse_occurred_at("2025-06-01 08:00:00") == datetime(2025, 6, 1, 8, 0, tzinfo=UTC)
    assert parse_occurred_at("garbage") is None
    assert parse_occurred_at("") is None


def test_normalize_tracking_rules_only():
    """无 resolver：规则层覆盖大部分事件，unknown 事件被丢弃。"""
    result = asyncio.run(normalize_tracking(RAW_USPS))
    assert result["carrier"] == "USPS"
    types = [e["event_type"] for e in result["events"]]
    assert types == ["picked_up", "in_transit", "out_for_delivery", "delivered"]
    assert result["dropped_unknown"] == 1  # Notice Left 被丢弃


def test_normalize_tracking_with_llm_resolver():
    """LLM 兜底：unknown 事件由 resolver 归一化后合并。"""

    async def resolver(unknown_events):
        assert len(unknown_events) == 1
        assert unknown_events[0]["event_type"] == "unknown"
        return [{"index": unknown_events[0]["index"], "event_type": "exception", "reason": "notice left → 异常"}]

    result = asyncio.run(normalize_tracking(RAW_USPS, unknown_resolver=resolver))
    types = [e["event_type"] for e in result["events"]]
    assert types == ["picked_up", "in_transit", "out_for_delivery", "delivered", "exception"]
    # 顺序按时间排序，Notice Left 在最后
    assert result["events"][-1]["location"] == "Brooklyn, US"


def test_normalize_tracking_skips_unparsable_time():
    """时间解析失败的事件丢弃（不阻塞）。"""
    raw = {
        "carrier": "USPS",
        "events": [
            {"event_type": "Acceptance", "occurred_at": "06/01/2025 08:00"},
            {"event_type": "Delivered", "occurred_at": "not-a-time"},
        ],
    }
    result = asyncio.run(normalize_tracking(raw))
    assert [e["event_type"] for e in result["events"]] == ["picked_up"]

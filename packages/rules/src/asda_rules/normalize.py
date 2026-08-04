"""物流轨迹归一化：carrier 别名 + 事件关键词规则（零 LLM 成本，覆盖主流物流商常见事件）。

策略（混合方案）：
1. 规则层：carrier 别名表 + 事件关键词表 → 覆盖 90%+ 常见事件（USPS/UPS/DHL/云途/燕文/4PX）
2. LLM 兜底：规则层识别为 unknown 的事件交给上游注入的 unknown_resolver（如 LLM），
   返回 [{index, event_type, reason}]，再合并回归一化结果
3. 学习闭环：LLM 归一化结果记录在 llm_call 证据/日志，运营可据此扩展 EVENT_RULES（越用越准）

时间解析失败或归一化后仍 unknown 的事件会被丢弃（不阻塞流水线，分析层天然容错）。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

# ---------- carrier 别名（大小写不敏感） ----------

CARRIER_ALIASES: dict[str, str] = {
    "usps": "USPS",
    "united states postal service": "USPS",
    "ups": "UPS",
    "united parcel service": "UPS",
    "dhl": "DHL",
    "dhl express": "DHL",
    "fedex": "FEDEX",
    "yanwen": "YANWEN",
    "yanwen express": "YANWEN",
    "云途": "YANWEN",
    "燕文": "YANWEN",
    "4px": "4PX",
    "递四方": "4PX",
    "amazon": "AMZN",
    "amzn": "AMZN",
    "fba": "AMZN",
}

# ---------- 事件关键词表（命中即归一化；顺序优先，命中即返回） ----------

EVENT_RULES: list[tuple[tuple[str, ...], str]] = [
    (("delivered", "已签收", "妥投", "签收成功"), "delivered"),
    (("out for delivery", "out_for_delivery", "派送中", "正在派送", "投递中"), "out_for_delivery"),
    (("picked up", "acceptance", "已揽收", "揽收", "收到快件"), "picked_up"),
    (("in transit", "in_transit", "运输中", "转运中", "在途", "发往"), "in_transit"),
    (("customs", "清关", "海关"), "customs"),
    (("exception", "failed", "delivery failed", "派送失败", "异常", "无法投递"), "exception"),
    (("returned", "return to sender", "退回", "退件"), "exception"),
]

# ---------- 时间解析（ISO8601 + 常见格式） ----------

_TIME_FORMATS = (
    "%Y-%m-%dT%H:%M:%S%z",
    "%Y-%m-%dT%H:%M:%S.%f%z",
    "%Y-%m-%d %H:%M:%S%z",
    "%Y-%m-%d %H:%M:%S",
    "%m/%d/%Y %H:%M",
    "%m/%d/%Y %I:%M %p",
    "%Y%m%d%H%M%S",
)


def parse_occurred_at(raw: str) -> datetime | None:
    """解析轨迹时间；支持 ISO8601 与常见物流商格式，失败返回 None（事件被丢弃）。"""
    if not raw:
        return None
    s = str(raw).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    for fmt in _TIME_FORMATS:
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def normalize_carrier(raw: str | None) -> str:
    """carrier 归一化：别名 → 标准码；未知原样大写。"""
    if not raw:
        return "UNKNOWN"
    key = str(raw).strip().lower()
    return CARRIER_ALIASES.get(key, str(raw).strip().upper()[:32])


_UNIFIED_EVENT_TYPES = {"picked_up", "in_transit", "customs", "out_for_delivery", "delivered", "exception"}


def normalize_event_type(raw_type: str, description: str | None = None) -> str:
    """事件类型归一化：已是统一枚举 → 幂等通过；否则关键词规则；仍不中 → 'unknown'（LLM 兜底）。"""
    t = str(raw_type).strip().lower()
    if t in _UNIFIED_EVENT_TYPES:
        return t
    text = f"{t} {description or ''}".lower()
    for keywords, event_type in EVENT_RULES:
        if any(k in text for k in keywords):
            return event_type
    return "unknown"


# ---------- 整条轨迹归一化 ----------

_VALID_EVENT_TYPES = {"picked_up", "in_transit", "customs", "out_for_delivery", "delivered", "exception", "unknown"}


async def normalize_tracking(
    raw: dict[str, Any],
    unknown_resolver: Callable[[list[dict[str, Any]]], Any] | None = None,
) -> dict[str, Any]:
    """归一化一条物流响应（connector 返回的原始 dict → 统一 schema）。

    流程：carrier 别名 → 逐事件（类型规则匹配 + 时间解析）→ 剩余 unknown 交
    unknown_resolver（如 LLM 归一化，返回 [{index, event_type, reason}]）→ 合并。
    时间解析失败或最终仍 unknown 的事件丢弃。
    """
    events_in = raw.get("events") or []
    normalized: list[dict[str, Any]] = []
    unknown_events: list[dict[str, Any]] = []

    for idx, ev in enumerate(events_in):
        occurred = parse_occurred_at(ev.get("occurred_at", ""))
        if occurred is None:
            continue  # 时间都无法解析的事件丢弃
        etype = normalize_event_type(str(ev.get("event_type", "")), ev.get("description"))
        entry = {
            "event_type": etype,
            "occurred_at": occurred.isoformat(),
            "location": ev.get("location"),
            "proof": ev.get("proof"),
        }
        if etype == "unknown":
            unknown_events.append({"index": idx, **entry})
        else:
            normalized.append(entry)

    # LLM 兜底：解析 unknown 事件的事件类型（resolver 可为 async 函数）
    if unknown_events and unknown_resolver is not None:
        try:
            resolved = await unknown_resolver(unknown_events) if unknown_resolver is not None else []
        except Exception:  # noqa: BLE001 —— 兜底失败不阻塞流水线
            resolved = []
        by_index = {int(r.get("index", -1)): r for r in resolved if r.get("event_type")}
        for ue in unknown_events:
            fix = by_index.get(ue["index"])
            etype = fix.get("event_type") if fix else "unknown"
            if etype in _VALID_EVENT_TYPES and etype != "unknown":
                normalized.append(
                    {
                        "event_type": etype,
                        "occurred_at": ue["occurred_at"],
                        "location": ue.get("location"),
                        "proof": ue.get("proof"),
                    }
                )

    normalized.sort(key=lambda e: e["occurred_at"])
    return {
        "order_number": raw.get("order_number"),
        "tracking_number": raw.get("tracking_number"),
        "carrier": normalize_carrier(raw.get("carrier")),
        "status": raw.get("status"),
        "events": normalized,
        "dropped_unknown": len(unknown_events),  # 最终仍 unknown 的事件数（含无 resolver 时）
    }

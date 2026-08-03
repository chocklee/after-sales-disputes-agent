"""Connector 协议：所有渠道接入实现同一接口（IMPLEMENTATION.md §6.1）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol


class NormalizedEvent(Protocol):
    """归一化入站事件（入队事件 schema）。"""

    event_id: str
    store_id: str
    channel: str
    channel_ref: str
    received_at: datetime
    text: str | None
    attachments: list[dict[str, Any]]
    order_hint: str | None


class Connector(Protocol):
    """拉取新事件，返回归一化事件列表；ack 按事件回执标记已处理（幂等游标）。"""

    async def poll(self) -> list[dict[str, Any]]: ...

    async def ack(self, event_id: str) -> None: ...

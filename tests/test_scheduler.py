"""PollingScheduler 单测：优先级 / 游标持久化 / 失败重试 / once 模式（全部替身，不触网）。"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from asda_connectors.scheduler import MemoryCursorStore, PollChannel, PollingScheduler


class FakeConnector:
    """可编程替身：按批次返回事件；ack/游标可断言。"""

    def __init__(self, batches: list[list[dict]], cursor_value: str | None = "c1") -> None:
        self.batches = list(batches)
        self.acked: list[str] = []
        self.cursor = cursor_value

    async def poll(self, cursor: str | None = None) -> list[dict]:
        return self.batches.pop(0) if self.batches else []

    async def ack(self, event_id: str) -> None:
        self.acked.append(event_id)


def _event(eid: str, channel: str = "messages", received_at: str | None = None) -> dict:
    return {"event_id": eid, "channel_ref": eid, "channel": channel,
            "received_at": received_at or datetime.now(UTC).isoformat()}


def _run(coro):
    return asyncio.run(coro)


def test_claims_polled_first_by_priority():
    """A2Z 索赔 priority=0 → 同一轮先轮询先处理（72h 响应时限最优先）。"""
    claims = FakeConnector([[{"event_id": "c1", "channel_ref": "c1", "channel": "a2z_claim",
                              "received_at": datetime.now(UTC).isoformat()}]])
    msgs = FakeConnector([[{"event_id": "m1", "channel_ref": "m1", "channel": "buyer_message",
                            "received_at": datetime.now(UTC).isoformat()}]])
    order: list[str] = []

    async def handler(ev: dict) -> None:
        order.append(ev["channel_ref"])

    scheduler = PollingScheduler(
        channels=[
            PollChannel(name="messages", poll_fn=msgs.poll, ack_fn=msgs.ack, interval_s=300, priority=5),
            PollChannel(name="claims", poll_fn=claims.poll, ack_fn=claims.ack, interval_s=60, priority=0),
        ],
        handler=handler,
    )
    _run(scheduler.run(once=True))
    assert order == ["c1", "m1"]  # claims 先处理
    assert claims.acked == ["c1"] and msgs.acked == ["m1"]


def test_cursor_persisted_after_poll():
    """轮询后游标写入 store（断点续拉）；恢复时写回 connector。"""
    batches = [[_event("e1"), _event("e2")], []]
    conn = FakeConnector(batches)
    store = MemoryCursorStore()

    scheduler = PollingScheduler(
        channels=[PollChannel(name="messages", poll_fn=conn.poll, interval_s=300,
                              cursor_key="messages", cursor_getter=lambda: conn.cursor)],
        handler=lambda ev: asyncio.sleep(0),
        cursor_store=store,
    )
    _run(scheduler.run(once=True))
    assert _run(store.get("messages")) == "c1"


def test_failed_event_not_acked_retried_next_round():
    """事件处理失败 → 不 ack；下轮重拉重试（不丢件）。"""
    fail = {"ok": False}

    async def handler(ev: dict) -> None:
        if not fail["ok"]:
            fail["ok"] = True
            raise RuntimeError("pipeline down")

    def make_scheduler() -> tuple[PollingScheduler, FakeConnector]:
        # 每轮新建实例：next_poll_at 归零，确保下一轮立即到期
        conn = FakeConnector([[_event("e1")], [_event("e1")]])
        scheduler = PollingScheduler(
            channels=[PollChannel(name="messages", poll_fn=conn.poll, ack_fn=conn.ack, interval_s=300,
                                  cursor_key="messages", cursor_getter=lambda: conn.cursor)],
            handler=handler,
            cursor_store=MemoryCursorStore(),
        )
        return scheduler, conn

    s1, conn1 = make_scheduler()
    _run(s1.run(once=True))  # 第一轮：失败，不 ack
    assert conn1.acked == []
    s2, conn2 = make_scheduler()
    _run(s2.run(once=True))  # 第二轮：成功，ack
    assert conn2.acked == ["e1"]


def test_channel_failure_does_not_break_others():
    """一个通道 poll 抛异常 → 记日志跳过，其他通道照常处理。"""
    def broken_poll(cursor=None):
        raise ConnectionError("imap down")

    msgs = FakeConnector([[_event("m1")]])
    order: list[str] = []

    async def handler(ev: dict) -> None:
        order.append(ev["channel_ref"])

    scheduler = PollingScheduler(
        channels=[
            PollChannel(name="email", poll_fn=broken_poll, interval_s=300, priority=0),
            PollChannel(name="messages", poll_fn=msgs.poll, ack_fn=msgs.ack, interval_s=300, priority=5),
        ],
        handler=handler,
    )
    _run(scheduler.run(once=True))
    assert order == ["m1"]  # email 挂了不影响站内信


def test_a2z_deadline_warning_logged(caplog):
    """A2Z 索赔剩余响应时间 <24h → WARNING 日志（最亏钱点需人盯）。"""
    filed = datetime.now(UTC) - timedelta(hours=60)  # 72h 时限剩 12h
    claims = FakeConnector([[{"event_id": "c1", "channel_ref": "claim-1", "channel": "a2z_claim",
                              "received_at": filed.isoformat()}]])

    scheduler = PollingScheduler(
        channels=[PollChannel(name="claims", poll_fn=claims.poll, interval_s=60, priority=0)],
        handler=lambda ev: asyncio.sleep(0),
        a2z_response_hours=72,
    )
    with caplog.at_level(logging.WARNING, logger="asda.scheduler"):
        _run(scheduler.run(once=True))
    assert any("a2z_deadline_urgent" in r.message for r in caplog.records)

"""Phase 2 修复验证单测：宽限期、每日/单笔退款上限、调度器游标与关闭、图片解析、并发复核锁、XSS。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
from asda_api.main import create_app
from asda_connectors.mailpit import MailpitConnector
from asda_connectors.scheduler import MemoryCursorStore, PollChannel, PollingScheduler
from asda_core.config import Settings
from asda_core.enums import CaseStatus, Channel, RiskBand
from asda_core.models import Case, Verdict
from asda_executors import Executor, MemoryActionRepository
from asda_pipeline import Pipeline
from asda_risk import hard_gates
from asda_rules import TrackingEvent, analyze_shipment

from tests.fakes import FakeLLM, FakePorts, make_event


def test_damage_report_grace_days_respected() -> None:
    now = datetime(2025, 6, 10, 12, 0, tzinfo=UTC)
    events = [
        TrackingEvent(event_type="picked_up", occurred_at=now - timedelta(days=5)),
        TrackingEvent(event_type="delivered", occurred_at=now - timedelta(days=2), proof={"signature": "J"}),
    ]
    within = analyze_shipment(events, now=now, damage_report_delay_days=2, damage_report_grace_days=3)
    assert not any(a.type == "late_damage_report" for a in within.anomalies)

    beyond = analyze_shipment(events, now=now, damage_report_delay_days=4, damage_report_grace_days=3)
    assert any(a.type == "late_damage_report" and a.days_after_delivery == 4 for a in beyond.anomalies)


def test_hard_gates_enforce_max_refund_and_daily_limit() -> None:
    gates_single = hard_gates(
        amount=160.0,
        auto_refund_limit=200.0,
        max_refund_per_case=150.0,
        buyer=None,
        evidence_score=0.9,
        verdict_confidence=0.9,
        has_policy_citation=True,
        sku_in_manual_review=False,
    )
    assert "G1" in gates_single

    gates_daily = hard_gates(
        amount=60.0,
        auto_refund_limit=100.0,
        max_refund_per_case=150.0,
        daily_refund_total=1950.0,
        daily_refund_limit=2000.0,
        buyer=None,
        evidence_score=0.9,
        verdict_confidence=0.9,
        has_policy_citation=True,
        sku_in_manual_review=False,
    )
    assert "G1_DAILY" in gates_daily

    async def _check_mem_repo() -> float:
        repo = MemoryActionRepository()
        await repo.create_pending(
            case_id=uuid4(), action_type="refund", idempotency_key="k1", amount=80.0
        )
        await repo.create_pending(
            case_id=uuid4(), action_type="replacement", idempotency_key="k2", amount=50.0
        )
        return await repo.sum_daily_refunds()

    assert asyncio.run(_check_mem_repo()) == 80.0


def test_mailpit_close_and_scheduler_holds_cursor_on_failure() -> None:
    conn = MailpitConnector()
    asyncio.run(conn.close())

    store = MemoryCursorStore()
    events = [
        {"event_id": "e1", "channel_ref": "e1", "received_at": "2026-01-01T00:00:00Z"},
        {"event_id": "e2", "channel_ref": "e2", "received_at": "2026-01-01T00:01:00Z"},
    ]

    async def poll(cursor: str | None) -> list[dict[str, Any]]:
        return list(events)

    async def failing_handler(ev: dict[str, Any]) -> None:
        if ev["event_id"] == "e2":
            raise RuntimeError("boom")

    s_fail = PollingScheduler(
        channels=[
            PollChannel(
                name="messages",
                poll_fn=poll,
                interval_s=300,
                cursor_key="messages",
                cursor_getter=lambda: "2026-01-01T00:01:00Z",
            )
        ],
        handler=failing_handler,
        cursor_store=store,
    )
    asyncio.run(s_fail.run(once=True))
    assert asyncio.run(store.get("messages")) is None

    s_ok = PollingScheduler(
        channels=[
            PollChannel(
                name="messages",
                poll_fn=poll,
                interval_s=300,
                cursor_key="messages",
                cursor_getter=lambda: "2026-01-01T00:01:00Z",
            )
        ],
        handler=lambda ev: asyncio.sleep(0),
        cursor_store=store,
    )
    asyncio.run(s_ok.run(once=True))
    assert asyncio.run(store.get("messages")) == "2026-01-01T00:01:00Z"


def test_image_analysis_partial_llm_output_does_not_fail() -> None:
    class PartialImageLLM(FakeLLM):
        async def analyze_image(self, image_bytes: bytes) -> dict[str, Any]:
            # 模型省略了 summary_en / package_damage_visible / confidence 等可选键
            return {"has_damage": True, "damage_type": "crack", "summary_en": None}

    ports = FakePorts()
    pipeline = Pipeline(ports=ports, llm=PartialImageLLM(), settings=Settings(_env_file=None))
    state = asyncio.run(
        pipeline.run(
            make_event(
                text="My phone case arrived cracked, see photo.",
                order_hint="113-1234567-8901234",
                attachments=[{"type": "image", "uri": "s3://mock/crack.jpg"}],
            )
        )
    )
    assert len(state["bundle"].images) == 1
    assert state["bundle"].images[0].has_damage is True
    assert state["bundle"].images[0].summary_en == ""


class _FakeLockRepo:
    def __init__(self, case: Case) -> None:
        self._case = case
        self._locks: dict[UUID, asyncio.Lock] = {}

    @asynccontextmanager
    async def lock_case(self, case_id: UUID):
        lock = self._locks.setdefault(case_id, asyncio.Lock())
        async with lock:
            yield

    async def get(self, case_id: UUID) -> Case | None:
        return self._case if case_id == self._case.id else None

    async def list(self, **_kw: Any) -> list[Case]:
        return [self._case]

    async def record_review_and_close(self, case: Case, **_kw: Any) -> Case:
        if self._case.status not in (CaseStatus.AWAITING_HUMAN, CaseStatus.ESCALATED):
            raise ValueError("already closed")
        self._case.transition(CaseStatus.CLOSED)
        return self._case


class _SlowPorts(FakePorts):
    async def refund(self, order_number: str, amount: float) -> dict[str, Any]:
        await asyncio.sleep(0.05)
        return await super().refund(order_number, amount)


def test_review_validation_and_concurrent_double_refund_prevention() -> None:
    case = Case(
        store_id="us-main",
        channel=Channel.BUYER_MESSAGE,
        channel_ref="msg_conc_1",
        order_number="113-1234567-8901234",
        status=CaseStatus.AWAITING_HUMAN,
        risk_band=RiskBand.YELLOW,
        verdict=Verdict(
            issue_type="damaged",
            liability="seller",
            confidence=0.9,
            suggested_action="refund",
            needs_human=True,
            source="rule",
        ),
        handoff={"suggested_action": "refund", "suggested_amount": 32.5},
    )
    fake_repo = _FakeLockRepo(case)
    ports = _SlowPorts()
    app = create_app(
        session_factory=lambda: None,
        ports=ports,
        executor=Executor(ports=ports, action_repo=MemoryActionRepository()),
    )
    app.state.repo = fake_repo

    async def _run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            bad_status = await client.get("/api/v1/cases", params={"status": "not_a_status"})
            assert bad_status.status_code == 422

            bad_neg = await client.post(
                f"/api/v1/cases/{case.id}/review",
                json={"decision": "modified", "action": "refund", "amount": 0},
            )
            assert bad_neg.status_code == 422

            over_limit = await client.post(
                f"/api/v1/cases/{case.id}/review",
                json={"decision": "modified", "action": "refund", "amount": 9999.0},
            )
            assert over_limit.status_code == 422

            r1, r2 = await asyncio.gather(
                client.post(
                    f"/api/v1/cases/{case.id}/review",
                    json={"decision": "modified", "action": "refund", "amount": 20.0},
                ),
                client.post(
                    f"/api/v1/cases/{case.id}/review",
                    json={"decision": "modified", "action": "refund", "amount": 25.0},
                ),
            )
            codes = sorted([r1.status_code, r2.status_code])
            assert codes == [200, 409]
            refund_calls = [c for c in ports.calls if c[0] == "refund"]
            assert len(refund_calls) == 1

    asyncio.run(_run())


def test_workbench_js_escapes_dynamic_fields() -> None:
    app_js = Path(__file__).resolve().parents[1] / "apps" / "api" / "static" / "app.js"
    text = app_js.read_text(encoding="utf-8")
    assert '<span class="badge ${esc(cls)}">${esc(text)}</span>' in text
    assert "${esc(c.case_no)}" in text
    assert '${esc(c.order_number || "无订单号")}' in text
    assert "encodeURIComponent(id)" in text

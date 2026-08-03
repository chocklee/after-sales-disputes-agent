"""人工工作台 API 集成测试：FastAPI + 真实 Postgres（连不上自动 skip）。

覆盖：healthz / 列表 / 详情 / 交接包 / 人工复核（confirmed/modified/rejected/非法状态）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any
from uuid import uuid4

import httpx
import pytest
from asda_api.main import create_app
from asda_core.config import Settings
from asda_core.enums import CaseStatus, Channel, RiskBand
from asda_core.models import Case, Verdict
from asda_repo import CaseRepository, apply_migrations, create_engine, create_session_factory
from sqlalchemy import text

from tests.fakes import FakePorts


@pytest.fixture(scope="module")
def loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


def run(loop: asyncio.AbstractEventLoop, coro: Coroutine[Any, Any, Any]) -> Any:
    return loop.run_until_complete(coro)


@pytest.fixture(scope="module")
def engine(loop):
    settings = Settings(_env_file=None)
    eng = create_engine(settings.database_url)
    try:
        run(loop, apply_migrations(eng))
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"Postgres 不可用（docker compose up -d）: {e}")
    yield eng
    run(loop, eng.dispose())


@pytest.fixture
def repo(engine):
    return CaseRepository(create_session_factory(engine))


@pytest.fixture(autouse=True)
def clean_tables(engine, loop):
    yield

    async def _clean() -> None:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM human_reviews"))
            await conn.execute(text("DELETE FROM actions"))
            await conn.execute(text("DELETE FROM audit_logs"))
            await conn.execute(text("DELETE FROM evidence"))
            await conn.execute(text("DELETE FROM cases"))

    run(loop, _clean())


def make_awaiting_case(order_number: str = "113-1234567-8901234") -> Case:
    case = Case(
        store_id="us-main",
        channel=Channel.BUYER_MESSAGE,
        channel_ref=f"msg_{uuid4().hex[:8]}",
        order_number=order_number,
        status=CaseStatus.AWAITING_HUMAN,
        risk_band=RiskBand.YELLOW,
        verdict=Verdict(
            issue_type="damaged", liability="seller", confidence=0.9,
            suggested_action="refund", needs_human=True, source="rule",
        ),
        handoff={"suggested_action": "refund", "suggested_amount": 32.5},
    )
    return case


def make_client(engine, ports: FakePorts) -> httpx.AsyncClient:
    app = create_app(session_factory=create_session_factory(engine), ports=ports)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def test_healthz(loop, engine):
    async def scenario() -> httpx.Response:
        async with make_client(engine, FakePorts()) as client:
            return await client.get("/healthz")

    resp = run(loop, scenario())
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_list_and_get_case(loop, engine, repo):
    case = run(loop, repo.create(make_awaiting_case()))

    async def scenario() -> tuple[httpx.Response, httpx.Response]:
        async with make_client(engine, FakePorts()) as client:
            listed = await client.get("/api/v1/cases")
            detail = await client.get(f"/api/v1/cases/{case.id}")
            return listed, detail

    listed, detail = run(loop, scenario())
    assert listed.status_code == 200
    assert len(listed.json()["cases"]) == 1
    assert listed.json()["cases"][0]["id"] == str(case.id)

    assert detail.status_code == 200
    body = detail.json()
    assert body["status"] == "awaiting_human"
    assert body["verdict"]["suggested_action"] == "refund"
    assert body["handoff"]["suggested_amount"] == 32.5


def test_list_filter_by_status(loop, engine, repo):
    run(loop, repo.create(make_awaiting_case()))
    c2 = make_awaiting_case()
    c2.status = CaseStatus.CLOSED
    run(loop, repo.create(c2))

    async def scenario() -> httpx.Response:
        async with make_client(engine, FakePorts()) as client:
            return await client.get("/api/v1/cases", params={"status": "awaiting_human"})

    resp = run(loop, scenario())
    cases = resp.json()["cases"]
    assert len(cases) == 1
    assert cases[0]["status"] == "awaiting_human"


def test_get_handoff(loop, engine, repo):
    case = run(loop, repo.create(make_awaiting_case()))

    async def scenario() -> httpx.Response:
        async with make_client(engine, FakePorts()) as client:
            return await client.get(f"/api/v1/cases/{case.id}/handoff")

    resp = run(loop, scenario())
    assert resp.status_code == 200
    assert resp.json()["handoff"]["suggested_action"] == "refund"


def test_review_confirmed_executes_refund(loop, engine, repo):
    case = run(loop, repo.create(make_awaiting_case()))
    ports = FakePorts()

    async def scenario() -> httpx.Response:
        async with make_client(engine, ports) as client:
            return await client.post(
                f"/api/v1/cases/{case.id}/review",
                json={"decision": "confirmed", "reviewer": "tester"},
            )

    resp = run(loop, scenario())
    assert resp.status_code == 200
    data = resp.json()
    assert data["case"]["status"] == "closed"
    assert data["executed"]["action"] == "refund"
    assert data["executed"]["status"] == "success"
    assert data["executed"]["payload"]["amount"] == 32.5
    # 动作确实执行：退款 + 通知邮件
    assert ("refund", {"order_id": "113-1234567-8901234", "amount": 32.5}) in ports.calls
    assert any(c[0] == "send_message" for c in ports.calls)
    # 学习闭环落库
    async def check_review() -> tuple[str | None, str | None]:
        async with engine.begin() as conn:
            hr = (
                await conn.execute(
                    text("SELECT decision FROM human_reviews WHERE case_id = :c"), {"c": case.id}
                )
            ).first()
            audit = (
                await conn.execute(
                    text("SELECT action FROM audit_logs WHERE case_id = :c"), {"c": case.id}
                )
            ).first()
            return (hr[0] if hr else None, audit[0] if audit else None)

    decision, audit_action = run(loop, check_review())
    assert decision == "confirmed"
    assert audit_action == "human.reviewed:confirmed"


def test_review_modified_replacement(loop, engine, repo):
    case = run(loop, repo.create(make_awaiting_case()))
    case.handoff["suggested_sku"] = "SKU-A1"
    run(loop, repo.update(case))
    ports = FakePorts()

    async def scenario() -> httpx.Response:
        async with make_client(engine, ports) as client:
            return await client.post(
                f"/api/v1/cases/{case.id}/review",
                json={"decision": "modified", "action": "replacement", "note": "换补发"},
            )

    resp = run(loop, scenario())
    assert resp.status_code == 200
    assert resp.json()["executed"]["action"] == "replacement"
    assert ("replacement", {"order_id": "113-1234567-8901234", "sku": "SKU-A1"}) in ports.calls


def test_review_rejected_no_action(loop, engine, repo):
    case = run(loop, repo.create(make_awaiting_case()))
    ports = FakePorts()

    async def scenario() -> httpx.Response:
        async with make_client(engine, ports) as client:
            return await client.post(
                f"/api/v1/cases/{case.id}/review",
                json={"decision": "rejected", "note": "证据不足", "reviewer": "tester"},
            )

    resp = run(loop, scenario())
    assert resp.status_code == 200
    assert resp.json()["case"]["status"] == "closed"
    assert ports.calls == []  # 拒绝不执行任何动作


def test_review_conflict_state(loop, engine, repo):
    case = run(loop, repo.create(make_awaiting_case()))
    run(loop, repo.record_review_and_close(case, decision="rejected"))  # 已关闭

    async def scenario() -> httpx.Response:
        async with make_client(engine, FakePorts()) as client:
            return await client.post(
                f"/api/v1/cases/{case.id}/review", json={"decision": "confirmed"}
            )

    resp = run(loop, scenario())
    assert resp.status_code == 409  # closed 不可复核


def test_review_not_found(loop, engine):
    async def scenario() -> httpx.Response:
        async with make_client(engine, FakePorts()) as client:
            return await client.post(
                f"/api/v1/cases/{uuid4()}/review", json={"decision": "confirmed"}
            )

    resp = run(loop, scenario())
    assert resp.status_code == 404

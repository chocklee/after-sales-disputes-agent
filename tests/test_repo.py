"""CaseRepository 集成测试：连 docker Postgres（infra/docker-compose.yml）。

前置：docker compose up -d（asda-postgres）
连不上时自动 skip（CI/无 docker 环境不阻塞）。

注意：asyncpg 连接绑定创建它的事件循环，所有 DB 操作必须在同一个 loop 中
执行——这里用模块级共享 loop（fixture），不能用 asyncio.run 每测试新建。
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any
from uuid import uuid4

import pytest
from asda_core.config import Settings
from asda_core.enums import CaseStatus, Channel, EvidenceType, RiskBand
from asda_core.models import Case, Verdict
from asda_repo import CaseRepository, apply_migrations, create_engine, create_session_factory
from sqlalchemy import text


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
            await conn.execute(text("DELETE FROM evidence"))
            await conn.execute(text("DELETE FROM cases"))

    run(loop, _clean())


def make_case() -> Case:
    case = Case(
        store_id="us-main",
        channel=Channel.BUYER_MESSAGE,
        channel_ref=f"msg_{uuid4().hex[:8]}",
        order_number="113-1234567-8901234",
    )
    case.add_evidence(EvidenceType.MESSAGE_TEXT, {"text": "hello"})
    case.add_evidence(EvidenceType.POLICY_CITATION, {"policy_id": "amz-us-return-5.1"})
    return case


def test_create_and_get(repo: CaseRepository, loop):
    case = make_case()
    saved = run(loop, repo.create(case))

    loaded = run(loop, repo.get(saved.id))
    assert loaded is not None
    assert loaded.store_id == "us-main"
    assert loaded.order_number == "113-1234567-8901234"
    assert loaded.status == CaseStatus.OPEN
    assert len(loaded.evidence) == 2
    types = {e.evidence_type for e in loaded.evidence}
    assert types == {EvidenceType.MESSAGE_TEXT, EvidenceType.POLICY_CITATION}


def test_create_is_idempotent_by_key(repo: CaseRepository, loop):
    case = make_case()
    first = run(loop, repo.create(case))
    second = run(loop, repo.create(case))  # 相同 store+channel+ref
    assert first.id == second.id
    loaded = run(loop, repo.get(first.id))
    assert len(loaded.evidence) == 2  # 不产生重复证据


def test_update_status_and_verdict(repo: CaseRepository, loop):
    case = run(loop, repo.create(make_case()))
    case.transition(CaseStatus.EVIDENCE_COLLECTING)
    case.transition(CaseStatus.ADJUDICATING)
    case.verdict = Verdict(
        issue_type="damaged", liability="seller", confidence=0.9,
        suggested_action="replacement", needs_human=False, source="rule",
    )
    case.risk_band = RiskBand.GREEN
    case.risk_score = 0.21

    updated = run(loop, repo.update(case))
    assert updated.status == CaseStatus.ADJUDICATING
    assert updated.verdict is not None
    assert updated.verdict.liability.value == "seller"
    assert updated.risk_band == RiskBand.GREEN
    assert updated.risk_score == 0.21


def test_list_filters(repo: CaseRepository, loop):
    c1 = make_case()
    c1.status = CaseStatus.AWAITING_HUMAN
    c1.risk_band = RiskBand.RED
    c2 = make_case()
    c2.status = CaseStatus.CLOSED
    c2.risk_band = RiskBand.GREEN
    run(loop, repo.create(c1))
    run(loop, repo.create(c2))

    awaiting = run(loop, repo.list(status=CaseStatus.AWAITING_HUMAN))
    assert len(awaiting) == 1
    assert awaiting[0].id == c1.id

    red = run(loop, repo.list(risk_band="red"))
    assert len(red) == 1
    assert red[0].id == c1.id

    all_cases = run(loop, repo.list())
    assert len(all_cases) == 2


def test_get_by_key(repo: CaseRepository, loop):
    case = run(loop, repo.create(make_case()))
    found = run(loop, repo.get_by_key("us-main", "buyer_message", case.channel_ref))
    assert found is not None
    assert found.id == case.id
    missing = run(loop, repo.get_by_key("us-main", "email", "nope"))
    assert missing is None

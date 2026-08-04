"""每周报表集成测试：连 docker Postgres（连不上自动 skip）。

种子：直接 ORM 插入本周/上周的 cases + actions，验证聚合口径与渲染。
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from asda_core.config import Settings
from asda_repo import build_weekly_report, create_engine, create_session_factory, render_csv, render_markdown
from asda_repo.orm import ActionORM, CaseORM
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
        from asda_repo import apply_migrations
        run(loop, apply_migrations(eng))
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"Postgres 不可用（docker compose up -d）: {e}")
    yield eng
    run(loop, eng.dispose())


@pytest.fixture
def session_factory(engine):
    return create_session_factory(engine)


@pytest.fixture(autouse=True)
def clean_tables(engine, loop):
    yield

    async def _clean() -> None:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM actions"))
            await conn.execute(text("DELETE FROM evidence"))
            await conn.execute(text("DELETE FROM cases"))

    run(loop, _clean())


def _insert_case(loop, session_factory, *, issue: str, liability: str, channel: str,
                 created_at: datetime, status: str = "closed") -> UUID:
    async def _go() -> None:
        nonlocal case_id
        async with session_factory() as s:
            case_id = uuid4()
            s.add(CaseORM(
                id=case_id, case_no=f"T-{uuid4().hex[:8]}", store_id="us-main",
                channel=channel, channel_ref=f"ref-{uuid4().hex[:8]}",
                order_number="113-1234567-8901234", issue_type=issue, liability=liability,
                status=status, created_at=created_at, updated_at=created_at,
            ))
            await s.commit()

    case_id = None
    run(loop, _go())
    return case_id


def _insert_refund(loop, session_factory, case_id, amount: float, created_at: datetime) -> None:
    async def _go() -> None:
        async with session_factory() as s:
            s.add(ActionORM(
                id=uuid4(), case_id=case_id, action_type="refund", amount=amount,
                currency="USD", status="success", actor="agent",
                idempotency_key=f"k-{uuid4().hex[:8]}", created_at=created_at,
                completed_at=created_at,
            ))
            await s.commit()

    run(loop, _go())


def test_weekly_report_aggregation(loop, session_factory):
    """本周：4 件（2 破损 1 丢件 1 质量，卖家 3 买家 1）+ 1 笔退款；上周 1 件（环比可见）。"""
    now = datetime.now(UTC)
    # 本周（周一~周日窗口内：用今天，一定在窗口内）
    _insert_case(loop, session_factory, issue="damaged", liability="seller", channel="buyer_message", created_at=now)
    _insert_case(loop, session_factory, issue="damaged", liability="seller", channel="return_request", created_at=now - timedelta(hours=2))
    _insert_case(loop, session_factory, issue="lost", liability="buyer", channel="a2z_claim", created_at=now - timedelta(hours=5))
    case_id = _insert_case(loop, session_factory, issue="quality", liability="seller", channel="email", created_at=now - timedelta(hours=3))
    _insert_refund(loop, session_factory, case_id, 32.5, now - timedelta(hours=1))
    # 上周（-7 天，仍在上一周窗口）
    _insert_case(loop, session_factory, issue="damaged", liability="seller", channel="buyer_message",
                 created_at=now - timedelta(days=7))

    report = run(loop, build_weekly_report(session_factory))
    assert report.total == 4
    by_issue = {r.key: r for r in report.by_issue}
    assert by_issue["damaged"].count == 2
    assert by_issue["damaged"].pct == round(2 / 4 * 100, 1)
    assert by_issue["lost"].count == 1 and by_issue["quality"].count == 1
    assert report.prev_week_total == 1
    assert report.issue_delta("damaged") == 1  # 本周 2 - 上周 1
    assert report.refund_amount == 32.5
    by_liability = {r.key: r for r in report.by_liability}
    assert by_liability["seller"].count == 3 and by_liability["buyer"].count == 1


def test_weekly_report_empty_week(loop, session_factory):
    """空周：总量 0、占比 0、渲染不崩。"""
    report = run(loop, build_weekly_report(session_factory))
    assert report.total == 0
    assert report.by_issue == []
    assert report.refund_amount == 0.0
    md = render_markdown(report)
    assert "案件总量：**0**" in md


def test_render_markdown_and_csv(loop, session_factory):
    now = datetime.now(UTC)
    _insert_case(loop, session_factory, issue="quality", liability="seller", channel="email", created_at=now)
    report = run(loop, build_weekly_report(session_factory))

    md = render_markdown(report)
    assert "每周退货原因报表" in md
    assert "| 质量投诉 | 1 |" in md
    assert "| 卖家 | 1 |" in md
    assert "| 邮件 | 1 |" in md

    csv = render_csv(report)
    assert csv.startswith("week_start,")
    assert "quality,质量投诉,1," in csv

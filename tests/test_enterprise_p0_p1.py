"""企业级 P0/P1 改造全量验证单测（全内存替身，不依赖外部 Postgres / LLM API）。

覆盖：
- Rollout 模式（shadow/copilot/canary/circuit breaker）
- adjudicate 异常转人工兜底 + email_order_not_found 自动回复门控
- 买家画像 get_buyer_history + G2 闸门（cases_7d / bad_review_flag）+ PII/画像不透传裁决 LLM
- partial_refund + build_a2z_defense_letter + /a2z-defense 端点
- PollingScheduler 分布式锁与 SIGTERM/request_stop 优雅退出
- API Bearer Auth / RBAC / store_id 隔离 / CORS / 双主管审批
- PII 脱敏 / JSON 日志 + request_id / X-Request-ID + /metrics Prometheus
- 运营周报 API（JSON/Markdown/CSV/history）+ 无 Message-ID 确定性哈希
- 离线黄金集 eval_runner
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
from asda_api.main import create_app
from asda_api.routes import reports as reports_route
from asda_connectors import MemoryLock, PollChannel, PollingScheduler, parse_email_message
from asda_core import metrics
from asda_core.config import Settings
from asda_core.enums import CaseStatus, Channel, EvidenceType, RiskBand
from asda_core.logging import JsonFormatter, request_id_var
from asda_core.models import Case, Verdict
from asda_executors import Executor, MemoryActionRepository
from asda_llm import redact_pii
from asda_pipeline import Pipeline, build_a2z_defense_letter
from asda_repo.reports import GroupRow, WeeklyReport

from tests.fakes import FakeLLM, FakePorts, make_event

ROOT = Path(__file__).resolve().parents[1]


class _EnterprisePorts(FakePorts):
    def __init__(self, buyer_profiles: dict[str, dict[str, Any]] | None = None) -> None:
        super().__init__()
        self.buyer_profiles = buyer_profiles or {}

    async def get_buyer_history(self, customer_id: str) -> dict[str, Any] | None:
        return self.buyer_profiles.get(customer_id)

    async def submit_a2z_defense(self, claim_id: str, content: str) -> dict[str, Any]:
        self.calls.append(("submit_a2z_defense", {"claim_id": claim_id, "len": len(content)}))
        return {"defense_id": f"def_{claim_id}", "status": "submitted"}


class _FakeCaseRepo:
    def __init__(self, cases: list[Case] | None = None) -> None:
        self._cases: dict[UUID, Case] = {c.id: c for c in (cases or [])}
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def lock_case(self, case_id: UUID):
        async with self._lock:
            yield

    async def list(
        self,
        *,
        status: CaseStatus | None = None,
        risk_band: str | None = None,
        channel: str | None = None,
        platform: str | None = None,
        limit: int = 50,
    ) -> list[Case]:
        items = list(self._cases.values())
        if status is not None:
            items = [c for c in items if c.status == status]
        if risk_band:
            items = [c for c in items if c.risk_band == risk_band]
        if channel:
            items = [c for c in items if c.channel == channel]
        if platform:
            items = [c for c in items if c.platform == platform]
        return items[:limit]

    async def get(self, case_id: UUID) -> Case | None:
        return self._cases.get(case_id)

    async def save_handoff(self, case_id: UUID, handoff: dict[str, Any]) -> Case | None:
        case = self._cases.get(case_id)
        if case is None:
            return None
        case.handoff = handoff
        return case

    async def record_review_and_close(
        self,
        case: Case,
        *,
        decision: str,
        modified_payload: dict[str, Any] | None = None,
        reviewer: str = "human",
        note: str | None = None,
    ) -> Case:
        stored = self._cases[case.id]
        if stored.status not in (CaseStatus.AWAITING_HUMAN, CaseStatus.ESCALATED):
            raise ValueError(f"invalid status: {stored.status}")
        stored.handoff = {
            **stored.handoff,
            "last_review": {
                "decision": decision,
                "modified_payload": modified_payload,
                "reviewer": reviewer,
                "note": note,
            },
        }
        stored.transition(CaseStatus.CLOSED)
        return stored


class _FakeReportRepo:
    def __init__(self) -> None:
        self.saved: list[dict[str, Any]] = []

    async def save(self, store_code: str, report: WeeklyReport) -> dict[str, Any]:
        item = {
            "id": str(uuid4()),
            "store_code": store_code,
            "week_start": report.week_start.isoformat(),
            "week_end": report.week_end.isoformat(),
            "summary": report.to_dict(),
            "created_at": datetime.now(UTC).isoformat(),
        }
        self.saved.append(item)
        return item

    async def list(self, store_code: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        items = self.saved
        if store_code is not None:
            items = [i for i in items if i["store_code"] == store_code]
        return items[:limit]


def _make_awaiting_case(*, store_id: str = "us-main", suggested_amount: float = 32.5) -> Case:
    return Case(
        store_id=store_id,
        channel=Channel.BUYER_MESSAGE,
        channel_ref=f"msg_{uuid4().hex[:8]}",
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
        handoff={"suggested_action": "refund", "suggested_amount": suggested_amount},
    )


def _green_damaged_event() -> dict[str, Any]:
    return make_event(
        channel="buyer_message",
        channel_ref=f"eval_{uuid4().hex[:8]}",
        order_hint="113-1234567-8901234",
        text="received broken phone case, crack on top corner",
        attachments=[{"type": "image", "uri": "cracked.jpg", "filename": "cracked.jpg"}],
    )


def test_rollout_modes_and_circuit_breaker() -> None:
    ports = _EnterprisePorts()
    llm = FakeLLM()

    # shadow 模式：绿色单不自动执行，转人工并在 handoff 记 shadow_decision
    shadow_pipe = Pipeline(
        ports=ports,
        llm=llm,
        settings=Settings(_env_file=None, execution_mode="shadow"),
    )
    shadow_state = asyncio.run(shadow_pipe.run(_green_damaged_event()))
    shadow_case: Case = shadow_state["case"]
    assert shadow_case.status == CaseStatus.AWAITING_HUMAN
    assert shadow_case.handoff["rollout_mode"] == "shadow"
    assert shadow_case.handoff["shadow_decision"]["would_execute"] is True
    assert not any(c[0] in ("refund", "replacement") for c in ports.calls)

    # copilot 模式：不自动执行，直接建议人工确认
    copilot_pipe = Pipeline(
        ports=ports,
        llm=llm,
        settings=Settings(_env_file=None, execution_mode="copilot"),
    )
    copilot_state = asyncio.run(copilot_pipe.run(_green_damaged_event()))
    copilot_case: Case = copilot_state["case"]
    assert copilot_case.status == CaseStatus.AWAITING_HUMAN
    assert copilot_case.handoff["rollout_mode"] == "copilot"
    assert not any(c[0] in ("refund", "replacement") for c in ports.calls)

    # canary 模式：金额/渠道超限降级人工，符合条件则自动执行
    canary_blocked = Pipeline(
        ports=ports,
        llm=llm,
        settings=Settings(
            _env_file=None,
            execution_mode="canary",
            canary_max_amount=10.0,
            canary_channels=["buyer_message"],
        ),
    )
    blocked_state = asyncio.run(canary_blocked.run(_green_damaged_event()))
    assert blocked_state["case"].status == CaseStatus.AWAITING_HUMAN
    assert not any(c[0] in ("refund", "replacement") for c in ports.calls)

    canary_wrong_channel = Pipeline(
        ports=ports,
        llm=llm,
        settings=Settings(
            _env_file=None,
            execution_mode="canary",
            canary_max_amount=50.0,
            canary_channels=["email"],
        ),
    )
    wrong_ch_state = asyncio.run(canary_wrong_channel.run(_green_damaged_event()))
    assert wrong_ch_state["case"].status == CaseStatus.AWAITING_HUMAN

    canary_ok = Pipeline(
        ports=ports,
        llm=llm,
        settings=Settings(
            _env_file=None,
            execution_mode="canary",
            canary_max_amount=50.0,
            canary_channels=["buyer_message"],
        ),
    )
    ok_state = asyncio.run(canary_ok.run(_green_damaged_event()))
    assert ok_state["case"].status == CaseStatus.CLOSED
    assert any(c[0] == "replacement" for c in ports.calls)

    # 误判熔断器：覆写率高于阈值且样本达标时强制降级为人工
    async def _bad_stats() -> tuple[int, int]:
        return (20, 2)  # 10% > 1%

    ports.calls.clear()
    cb_pipe = Pipeline(
        ports=ports,
        llm=llm,
        settings=Settings(
            _env_file=None,
            execution_mode="full",
            misjudgment_circuit_breaker_rate=0.01,
            misjudgment_min_samples=10,
        ),
        review_stats_provider=_bad_stats,
    )
    cb_state = asyncio.run(cb_pipe.run(_green_damaged_event()))
    assert cb_state["case"].status == CaseStatus.AWAITING_HUMAN
    assert cb_state["case"].handoff["rollout_mode"] == "copilot"
    assert not any(c[0] in ("refund", "replacement") for c in ports.calls)


def test_adjudicate_error_escalation_and_email_reply_guard() -> None:
    class _BrokenLLM(FakeLLM):
        async def adjudicate(self, **kwargs: Any) -> Verdict:
            raise RuntimeError("LLM upstream timeout")

    ports = _EnterprisePorts()
    llm = _BrokenLLM()
    settings = Settings(_env_file=None, auto_reply_unmatched_email=False, execution_mode="full")
    pipe = Pipeline(ports=ports, llm=llm, settings=settings)

    # 规则未命中且 adjudicate 抛异常 → 兜底 escalate（不崩）
    ambiguous_ev = make_event(
        channel="buyer_message",
        channel_ref="ambig_err_01",
        order_hint="113-1234567-8901234",
        text="hello could someone clarify the warranty terms please",
    )
    state = asyncio.run(pipe.run(ambiguous_ev))
    case: Case = state["case"]
    assert case.status == CaseStatus.AWAITING_HUMAN
    assert "adjudicate_failed" in (case.handoff.get("error") or "")

    # 邮件未匹配订单且 auto_reply_unmatched_email=False → 仅生成草稿，不自动发信
    unmatched_email = make_event(
        channel="email",
        channel_ref="unmatched_mail_01",
        from_email="buyer@example.com",
        text="Hi, I lost my invoice, can you check my order?",
    )
    mail_state = asyncio.run(pipe.run(unmatched_email))
    mail_case: Case = mail_state["case"]
    assert mail_case.status == CaseStatus.ESCALATED
    assert not any(c[0] == "send_email" for c in ports.calls)
    assert any(
        ev.evidence_type == EvidenceType.MESSAGE_TEXT and ev.payload.get("kind") == "draft_email_reply"
        for ev in mail_case.evidence
    )


def test_buyer_history_g2_and_prompt_isolation() -> None:
    ports = _EnterprisePorts(
        buyer_profiles={
            "CUST-999": {
                "customer_id": "CUST-999",
                "a2z_count_90d": 0,
                "refund_rate_90d": 0.05,
                "cases_7d": 3,
                "bad_review_flag": True,
            }
        }
    )
    # 绑定客户 ID 到真实 fixture 订单
    ports.orders["113-1234567-8901234"]["customer_id"] = "CUST-999"
    llm = FakeLLM()
    pipe = Pipeline(ports=ports, llm=llm, settings=Settings(_env_file=None, gate_g2_cases_7d=2))

    # 1) 命中 G2 硬闸门并写入 BUYER_PROFILE 证据
    state_g2 = asyncio.run(pipe.run(_green_damaged_event()))
    case_g2: Case = state_g2["case"]
    assert "G2" in state_g2["gates"]
    assert case_g2.risk_band == RiskBand.RED
    assert case_g2.status == CaseStatus.AWAITING_HUMAN
    assert any(ev.evidence_type == EvidenceType.BUYER_PROFILE for ev in case_g2.evidence)

    # 2) LLM adjudicate 参数不包含 buyer_profile（防止偏见影响裁决）
    llm_trigger_ev = make_event(
        channel="buyer_message",
        channel_ref="prompt_iso_01",
        order_hint="113-1234567-8901234",
        text="can you check the material spec for this case?",
    )
    asyncio.run(pipe.run(llm_trigger_ev))
    assert llm.last_adjudicate_kwargs is not None
    assert "buyer_profile" not in llm.last_adjudicate_kwargs


def test_partial_refund_and_a2z_defense_flow() -> None:
    ports = _EnterprisePorts()
    mem_repo = MemoryActionRepository()
    executor = Executor(ports=ports, action_repo=mem_repo)
    case = _make_awaiting_case()
    case.add_evidence(
        EvidenceType.LOGISTICS_EVENT,
        {"carrier": "UPS", "tracking_number": "1Z999AA101", "delivered": True, "anomalies": []},
    )

    # partial_refund 执行并计入每日退款统计
    res = asyncio.run(
        executor.execute(case, "partial_refund", params={"order_number": case.order_number, "amount": 12.5})
    )
    assert res.status == "success"
    assert res.payload and res.payload.get("partial") is True
    assert asyncio.run(mem_repo.sum_daily_refunds()) == 12.5

    # A-to-z 抗辩函生成与 API 提交
    draft = build_a2z_defense_letter(case)
    assert "A-to-Z Guarantee Claim Defense" in draft
    assert case.order_number in draft

    fake_repo = _FakeCaseRepo([case])
    app = create_app(
        session_factory=lambda: None,
        ports=ports,
        executor=executor,
        settings=Settings(_env_file=None),
    )
    app.state.repo = fake_repo

    async def _run_api() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            dry = await client.post(
                f"/api/v1/cases/{case.id}/a2z-defense",
                json={"dry_run": True},
            )
            assert dry.status_code == 200
            assert dry.json()["dry_run"] is True
            assert "113-1234567-8901234" in dry.json()["draft"]

            live = await client.post(
                f"/api/v1/cases/{case.id}/a2z-defense",
                json={"dry_run": False, "reviewer": "lead_01"},
            )
            assert live.status_code == 200
            assert live.json()["executed"]["action"] == "a2z_defense"
            assert live.json()["executed"]["status"] == "success"

    asyncio.run(_run_api())
    assert any(c[0] == "submit_a2z_defense" for c in ports.calls)


def test_scheduler_distributed_lock_and_graceful_stop() -> None:
    lock = MemoryLock()
    handled: list[str] = []

    async def _poll(cursor: str | None) -> list[dict[str, Any]]:
        return [{"event_id": "e1", "channel_ref": "r1"}]

    async def _ack(event_id: str) -> None:
        return None

    async def _handler(ev: dict[str, Any]) -> None:
        handled.append(ev["event_id"])

    ch = PollChannel(name="msgs", poll_fn=_poll, ack_fn=_ack, interval_s=60)
    scheduler = PollingScheduler(
        channels=[ch],
        handler=_handler,
        lock=lock,
    )

    async def _test_lock_and_stop() -> None:
        # 锁已被占用时，本轮跳过轮询
        acquired = await lock.try_acquire("asda:scheduler:msgs")
        assert acquired is True
        try:
            await scheduler.run(once=True)
            assert handled == []
        finally:
            await lock.release("asda:scheduler:msgs")

        # 锁释放后恢复轮询
        ch.next_poll_at = 0.0
        await scheduler.run(once=True)
        assert handled == ["e1"]

        # request_stop 能在 run_forever 启动后迅速中断等待循环
        task = asyncio.create_task(scheduler.run(once=False))
        await asyncio.sleep(0.05)
        scheduler.request_stop()
        await asyncio.wait_for(task, timeout=1.0)

    asyncio.run(_test_lock_and_stop())


def test_api_auth_rbac_store_isolation_cors_and_dual_approval() -> None:
    case_us = _make_awaiting_case(store_id="us-main", suggested_amount=80.0)
    case_eu = _make_awaiting_case(store_id="eu-de", suggested_amount=20.0)
    fake_repo = _FakeCaseRepo([case_us, case_eu])
    ports = _EnterprisePorts()
    settings = Settings(
        _env_file=None,
        auth_enabled=True,
        auth_tokens={
            "tok-viewer": {"user_id": "viewer_1", "role": "viewer", "store_id": "us-main"},
            "tok-agent": {"user_id": "agent_1", "role": "agent", "store_id": "us-main"},
            "tok-sup1": {"user_id": "sup_1", "role": "supervisor", "store_id": "us-main"},
            "tok-sup2": {"user_id": "sup_2", "role": "supervisor", "store_id": "*"},
        },
        cors_origins=["https://workbench.internal"],
        dual_approval_enabled=True,
        dual_approval_threshold=50.0,
    )
    app = create_app(
        session_factory=lambda: None,
        ports=ports,
        executor=Executor(ports=ports, action_repo=MemoryActionRepository()),
        settings=settings,
    )
    app.state.repo = fake_repo

    async def _run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            # 未带 Token → 401；错误 Token → 401
            assert (await client.get("/api/v1/cases")).status_code == 401
            assert (await client.get("/api/v1/cases", headers={"Authorization": "Bearer wrong"})).status_code == 401

            # 店铺隔离 + CORS 头
            list_us = await client.get(
                "/api/v1/cases",
                headers={"Authorization": "Bearer tok-viewer", "Origin": "https://workbench.internal"},
            )
            assert list_us.status_code == 200
            assert list_us.headers.get("access-control-allow-origin") == "https://workbench.internal"
            assert [c["id"] for c in list_us.json()["cases"]] == [str(case_us.id)]

            eu_get = await client.get(
                f"/api/v1/cases/{case_eu.id}",
                headers={"Authorization": "Bearer tok-viewer"},
            )
            assert eu_get.status_code == 403

            # viewer 无权执行 review → 403
            viewer_post = await client.post(
                f"/api/v1/cases/{case_us.id}/review",
                headers={"Authorization": "Bearer tok-viewer"},
                json={"decision": "confirmed"},
            )
            assert viewer_post.status_code == 403

            # 双主管审批：$80 >= $50，首次审批返回 pending_second_approval 且不执行退款
            first = await client.post(
                f"/api/v1/cases/{case_us.id}/review",
                headers={"Authorization": "Bearer tok-sup1"},
                json={"decision": "confirmed"},
            )
            assert first.status_code == 200
            assert first.json()["status"] == "pending_second_approval"
            assert first.json()["pending_approval"]["first_actor"] == "sup_1"
            assert not any(c[0] == "refund" for c in ports.calls)

            # 同人二次审批 → 409
            same_actor = await client.post(
                f"/api/v1/cases/{case_us.id}/review",
                headers={"Authorization": "Bearer tok-sup1"},
                json={"decision": "confirmed"},
            )
            assert same_actor.status_code == 409

            # 非主管角色二次审批 → 403
            agent_second = await client.post(
                f"/api/v1/cases/{case_us.id}/review",
                headers={"Authorization": "Bearer tok-agent"},
                json={"decision": "confirmed"},
            )
            assert agent_second.status_code == 403

            # 另一位主管二次审批 → 执行退款并关闭（reviewer 绑定为 sup_2）
            second = await client.post(
                f"/api/v1/cases/{case_us.id}/review",
                headers={"Authorization": "Bearer tok-sup2"},
                json={"decision": "confirmed"},
            )
            assert second.status_code == 200
            assert second.json()["executed"]["status"] == "success"
            assert second.json()["case"]["status"] == "closed"
            assert second.json()["case"]["handoff"]["last_review"]["reviewer"] == "sup_2"

    asyncio.run(_run())


def test_pii_redaction_json_logging_and_metrics() -> None:
    metrics.reset()

    raw = (
        "Order 113-1234567-8901234 from buyer@example.com, phone +1 415-555-0199, "
        "card 4111-2222-3333-4444, ssn 123-45-6789."
    )
    masked = redact_pii(raw)
    assert "113-1234567-8901234" in masked
    assert "buyer@example.com" not in masked
    assert "4111-2222-3333-4444" not in masked
    assert "123-45-6789" not in masked
    assert "415-555-0199" not in masked

    # JsonFormatter 输出合法 JSON 并携带 request_id
    formatter = JsonFormatter()
    token = request_id_var.set("req-abc-123")
    try:
        record = logging.LogRecord(
            name="asda.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="hello world",
            args=(),
            exc_info=None,
        )
        parsed = json.loads(formatter.format(record))
        assert parsed["request_id"] == "req-abc-123"
        assert parsed["message"] == "hello world"
        assert parsed["level"] == "INFO"
    finally:
        request_id_var.reset(token)

    # HTTP 中间件返回 X-Request-ID 且 /metrics 输出 Prometheus 指标
    app = create_app(
        session_factory=lambda: None,
        ports=_EnterprisePorts(),
        executor=Executor(ports=_EnterprisePorts(), action_repo=MemoryActionRepository()),
        settings=Settings(_env_file=None, log_format="json"),
    )

    async def _run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            hz = await client.get("/healthz", headers={"X-Request-ID": "trace-42"})
            assert hz.status_code == 200
            assert hz.headers.get("x-request-id") == "trace-42"

            prom = await client.get("/metrics")
            assert prom.status_code == 200
            assert "asda_http_requests_total" in prom.text

    asyncio.run(_run())


def test_weekly_reports_api_and_deterministic_email_hash(monkeypatch: Any) -> None:
    sample_report = WeeklyReport(
        week_start=date(2026, 12, 7),
        week_end=date(2026, 12, 13),
        total=10,
        by_issue=[GroupRow(key="damaged", label="运输破损", count=6, pct=60.0)],
        by_channel=[GroupRow(key="buyer_message", label="站内信", count=8, pct=80.0)],
        refund_amount=120.0,
        prev_week_total=8,
        prev_week_issue={"damaged": 4},
    )

    async def _fake_build(session_factory: Any, week_end: date | None = None) -> WeeklyReport:
        return sample_report

    monkeypatch.setattr(reports_route, "build_weekly_report", _fake_build)

    fake_report_repo = _FakeReportRepo()
    app = create_app(
        session_factory=lambda: None,
        ports=_EnterprisePorts(),
        executor=Executor(ports=_EnterprisePorts(), action_repo=MemoryActionRepository()),
        settings=Settings(
            _env_file=None,
            auth_enabled=True,
            auth_tokens={
                "tok-us": {"user_id": "us_op", "role": "viewer", "store_id": "us-main"},
            },
        ),
    )
    app.state.report_repo = fake_report_repo

    async def _run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            headers = {"Authorization": "Bearer tok-us"}
            js = await client.get("/api/v1/reports/weekly?save=true&store_code=us-main", headers=headers)
            assert js.status_code == 200
            assert js.json()["report"]["total"] == 10
            assert len(fake_report_repo.saved) == 1

            md = await client.get("/api/v1/reports/weekly?format=markdown&store_code=us-main", headers=headers)
            assert md.status_code == 200
            assert "每周退货原因报表" in md.text

            csv_resp = await client.get("/api/v1/reports/weekly?format=csv&store_code=us-main", headers=headers)
            assert csv_resp.status_code == 200
            assert "total_cases" in csv_resp.text

            # 跨店铺访问历史周报被拦截
            eu_hist = await client.get("/api/v1/reports/weekly/history?store_code=eu-de", headers=headers)
            assert eu_hist.status_code == 403

            us_hist = await client.get("/api/v1/reports/weekly/history", headers=headers)
            assert us_hist.status_code == 200
            assert len(us_hist.json()["reports"]) == 1

    asyncio.run(_run())

    # 无 Message-ID 邮件在多次解析时生成稳定 deterministic SHA-256 channel_ref
    raw_email = (
        b"From: customer@example.com\r\n"
        b"To: support@store.example.com\r\n"
        b"Subject: Question\r\n"
        b"Date: Sun, 13 Dec 2026 10:00:00 +0000\r\n"
        b"\r\n"
        b"Hello, where is my order?\r\n"
    )
    parsed_1 = parse_email_message(raw_email)
    parsed_2 = parse_email_message(raw_email)
    assert parsed_1["channel_ref"].startswith("no-mid-")
    assert parsed_1["channel_ref"] == parsed_2["channel_ref"]


def test_offline_eval_runner_seed_accuracy() -> None:
    import sys

    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from eval_runner import DEFAULT_CASES, run_eval  # type: ignore[import-not-found]

    results, accuracy = asyncio.run(run_eval(DEFAULT_CASES))
    assert len(results) == 6
    assert accuracy >= 0.80

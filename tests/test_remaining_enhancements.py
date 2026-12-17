"""after-sales-disputes-agent 第一类第 1-4 项单测：Bad Case 回流、队列解耦、幂等键透传、SP-API/物流/S3 适配器与连接池调优。"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
from asda_connectors import (
    AmazonSpApiConnector,
    CarrierTrackingConnector,
    EventWorker,
    MemoryTaskQueue,
    PollChannel,
    PollingScheduler,
    RedisStreamsTaskQueue,
    S3AttachmentStore,
)
from asda_core.eval_feedback import export_bad_cases_to_jsonl
from asda_executors import Executor, MemoryActionRepository
from asda_repo.db import create_engine
from fastapi.testclient import TestClient


def test_bad_case_feedback_export_dedup_and_pii_redaction(tmp_path: Path) -> None:
    out = tmp_path / "bad_cases.jsonl"
    records = [
        {
            "case_id": "bad_001",
            "channel": "buyer_message",
            "order_hint": "113-1111111-2222222",
            "text": "Call me at 13800138000 or mail a@b.com, product broken",
            "agent_action": "reject",
            "human_action": "refund",
            "overridden": True,
        },
        {
            "case_id": "good_001",
            "text": "all good",
            "agent_action": "refund",
            "human_action": "refund",
            "overridden": False,
        },
        {
            "case_id": "bad_001",
            "text": "duplicate",
            "overridden": True,
            "human_action": "refund",
        },
    ]
    stats = export_bad_cases_to_jsonl(records, out, redact=True)
    assert stats == {"exported": 1, "skipped_duplicate": 1, "skipped_non_bad": 1}
    row = json.loads(out.read_text(encoding="utf-8").strip())
    assert row["case_id"] == "bad_001"
    assert row["expected"]["action"] == "refund"
    assert "13800138000" not in row["text"]
    assert "a@b.com" not in row["text"]


def test_memory_and_redis_streams_queue_and_scheduler_worker_decoupling() -> None:
    async def _run() -> None:
        q = MemoryTaskQueue()
        handled: list[str] = []

        async def _handle(ev: dict) -> None:
            handled.append(str(ev["event_id"]))

        ch = PollChannel(
            name="messages",
            poll_fn=lambda _c: asyncio.sleep(0, result=[{"event_id": "e-1"}, {"event_id": "e-2"}]),
        )
        sched = PollingScheduler([ch], handler=_handle, task_queue=q)
        await sched.run(once=True)
        # Scheduler 入队模式下不会同步调 handler
        assert handled == []

        worker = EventWorker(q, _handle, poll_block_ms=50)
        count = await worker.run(max_messages=2)
        assert count == 2
        assert handled == ["e-1", "e-2"]
        assert q.acked == {"mem-1", "mem-2"}

        # 验证 RedisStreamsTaskQueue 命令协议
        calls: list[tuple[str, tuple]] = []

        class FakeRedis:
            async def xgroup_create(self, *args, **kwargs):
                calls.append(("xgroup_create", args))

            async def xadd(self, stream, fields):
                calls.append(("xadd", (stream, fields)))
                return "1700-0"

            async def xreadgroup(self, **kwargs):
                calls.append(("xreadgroup", (kwargs["stream"] if "stream" in kwargs else kwargs["streams"],)))
                return [(kwargs["streams"].keys().__iter__().__next__(), [("1700-0", {"payload": '{"event_id":"e-r1"}'})])]

            async def xack(self, stream, group, msg_id):
                calls.append(("xack", (stream, group, msg_id)))

        rq = RedisStreamsTaskQueue("redis://localhost:6379/0", client=FakeRedis())
        mid = await rq.enqueue({"event_id": "e-r1"})
        assert mid == "1700-0"
        msg = await rq.dequeue(block_ms=10)
        assert msg is not None and msg.payload["event_id"] == "e-r1"
        await rq.ack(msg.message_id)
        assert any(c[0] == "xack" for c in calls)

    asyncio.run(_run())


def test_executor_passes_idempotency_key_to_ports_and_keeps_legacy_stubs() -> None:
    seen_keys: list[str] = []

    class ModernPort:
        async def refund(self, order_id: str, amount: float, *, idempotency_key: str | None = None):
            seen_keys.append(idempotency_key or "")
            return {"refund_id": "rf_1"}

    class LegacyPort:
        async def refund(self, order_id: str, amount: float):
            return {"refund_id": "rf_legacy"}

    case = SimpleNamespace(id=uuid4(), order_number="113-1234567-0000001", channel_ref="ch-1")

    async def _run() -> None:
        res1 = await Executor(ModernPort(), MemoryActionRepository()).execute(
            case, "refund", params={"order_number": case.order_number, "amount": 12.0}
        )
        assert res1.status == "success"
        assert len(seen_keys) == 1 and seen_keys[0].startswith(f"{case.id}:refund:")

        res2 = await Executor(LegacyPort(), MemoryActionRepository()).execute(
            case, "refund", params={"order_number": case.order_number, "amount": 12.0}
        )
        assert res2.status == "success"

    asyncio.run(_run())


def test_production_sp_api_carrier_and_s3_connectors_offline() -> None:
    lwa_calls = 0
    refund_attempts = 0
    captured_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal lwa_calls, refund_attempts
        if "auth/o2/token" in str(request.url):
            lwa_calls += 1
            return httpx.Response(200, json={"access_token": "lwa-tok-1", "expires_in": 3600})
        if "/refunds" in str(request.url):
            refund_attempts += 1
            captured_headers.append(dict(request.headers))
            if refund_attempts == 1:
                return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": "rate_limited"})
            return httpx.Response(200, json={"refund_id": "amz_rf_1"})
        if "/trackings/" in str(request.url):
            return httpx.Response(
                200,
                json={"carrier": "UPS", "tracking_number": "1Z999", "status": "delivered", "events": [{"code": "D"}]},
            )
        return httpx.Response(404)

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            sp = AmazonSpApiConnector(
                client_id="cid",
                client_secret="sec",
                refresh_token="ref",
                retry_base_s=0.0,
                client=client,
            )
            out = await sp.refund("113-1", 15.0, idempotency_key="idem-xyz")
            assert out["refund_id"] == "amz_rf_1"
            assert lwa_calls == 1  # token cached across 429 retry
            assert refund_attempts == 2
            assert captured_headers[-1]["x-amz-access-token"] == "lwa-tok-1"
            assert captured_headers[-1]["idempotency-key"] == "idem-xyz"

            carrier = CarrierTrackingConnector(base_url="https://carrier.example.com", api_key="ck", client=client)
            trk = await carrier.get_tracking_by_order("113-1")
            assert trk is not None and trk["carrier"] == "UPS"

        class FakeBody:
            def __init__(self, data: bytes) -> None:
                self._data = data

            def read(self) -> bytes:
                return self._data

        class FakeS3:
            def get_object(self, Bucket: str, Key: str):
                return {"Body": FakeBody(b"img-bytes")}

        store = S3AttachmentStore("prod-bucket", max_bytes=100, s3_client=FakeS3())
        assert await store.get_attachment("s3://prod-bucket/claims/1.jpg") == b"img-bytes"
        assert await store.get_attachment("s3://prod-bucket/../../etc/passwd") is None

    asyncio.run(_run())


def test_db_pool_tuning_parameters(monkeypatch) -> None:
    pg = create_engine(
        "postgresql+asyncpg://u:p@localhost:5432/asda",
        pool_size=15,
        max_overflow=30,
        pool_timeout=45,
        pool_recycle=900,
    )
    try:
        assert pg.pool.size() == 15  # type: ignore[attr-defined]
        assert pg.pool._max_overflow == 30  # type: ignore[attr-defined]
        assert pg.pool._recycle == 900  # type: ignore[attr-defined]
    finally:
        asyncio.run(pg.dispose())

    captured: dict = {}

    def fake_create(url: str, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return object()

    monkeypatch.setattr("asda_repo.db.create_async_engine", fake_create)
    create_engine("sqlite+aiosqlite:///:memory:")
    assert "pool_size" not in captured["kwargs"]


def test_demo_workbench_auth_rbac_and_store_isolation() -> None:
    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from scripts.run_demo_workbench import build_demo_app

    client = TestClient(build_demo_app())

    cfg = client.get("/api/v1/auth/config")
    assert cfg.status_code == 200
    cfg_data = cfg.json()
    assert cfg_data["auth_enabled"] is True
    assert cfg_data["dual_approval_enabled"] is True
    assert len(cfg_data["demo_accounts"]) == 4

    assert client.get("/api/v1/cases").status_code == 401
    assert client.post("/api/v1/auth/login", json={"username": "us_agent", "password": "wrong"}).status_code == 401

    def _login(username: str, password: str) -> dict[str, str]:
        resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
        assert resp.status_code == 200
        token = resp.json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    agent_hdr = _login("us_agent", "agent123")
    me = client.get("/api/v1/auth/me", headers=agent_hdr)
    assert me.status_code == 200
    assert me.json()["user_id"] == "us_agent"
    assert me.json()["role"] == "agent"
    assert me.json()["store_id"] == "us-main"

    agent_cases = client.get("/api/v1/cases", headers=agent_hdr).json()["cases"]
    assert len(agent_cases) == 4
    assert {c["store_id"] for c in agent_cases} == {"us-main"}

    agent_weekly = client.get("/api/v1/reports/weekly?format=json", headers=agent_hdr)
    assert agent_weekly.status_code == 200
    assert agent_weekly.json()["report"]["total_cases"] == 4

    viewer_hdr = _login("viewer", "viewer123")
    viewer_cases = client.get("/api/v1/cases", headers=viewer_hdr).json()["cases"]
    assert len(viewer_cases) == 6

    case_0001 = next(c for c in agent_cases if c["case_no"] == "CASE-202612-0001")
    viewer_rev = client.post(
        f"/api/v1/cases/{case_0001['id']}/review",
        headers=viewer_hdr,
        json={"decision": "confirmed", "reviewer": "viewer"},
    )
    assert viewer_rev.status_code == 403

    first_rev = client.post(
        f"/api/v1/cases/{case_0001['id']}/review",
        headers=agent_hdr,
        json={"decision": "confirmed", "reviewer": "us_agent"},
    )
    assert first_rev.status_code == 200
    assert first_rev.json()["status"] == "pending_second_approval"

    super_hdr = _login("us_supervisor", "super123")
    second_rev = client.post(
        f"/api/v1/cases/{case_0001['id']}/review",
        headers=super_hdr,
        json={"decision": "confirmed", "reviewer": "us_supervisor"},
    )
    assert second_rev.status_code == 200
    second_data = second_rev.json()
    assert second_data["case"]["status"] == "closed"
    assert second_data["executed"]["status"] == "success"


def test_case_attachment_image_endpoint_auth_and_isolation() -> None:
    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from asda_core.enums import EvidenceType

    from scripts.run_demo_workbench import build_demo_app

    app = build_demo_app()
    cases = asyncio.run(app.state.repo.list(limit=10))
    target = cases[0]
    target.add_evidence(
        EvidenceType.IMAGE_ANALYSIS,
        {
            "image_ref": "s3://mock-bucket/images/cracked_case_01.jpg",
            "has_damage": True,
            "confidence": 0.92,
            "summary_en": "Visible crack on corner.",
        },
    )

    client = TestClient(app)
    valid_uri = "s3://mock-bucket/images/cracked_case_01.jpg"
    assert client.get(f"/api/v1/cases/{target.id}/attachment", params={"uri": valid_uri}).status_code == 401

    login = client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin123"})
    assert login.status_code == 200
    hdr = {"Authorization": f"Bearer {login.json()['access_token']}"}

    ok_resp = client.get(
        f"/api/v1/cases/{target.id}/attachment",
        params={"uri": valid_uri},
        headers=hdr,
    )
    assert ok_resp.status_code == 200
    assert ok_resp.headers["content-type"].startswith("image/jpeg")
    assert len(ok_resp.content) > 100

    unreferenced = client.get(
        f"/api/v1/cases/{target.id}/attachment",
        params={"uri": "s3://mock-bucket/images/earbuds_damaged.jpg"},
        headers=hdr,
    )
    assert unreferenced.status_code == 404

    traversal = client.get(
        f"/api/v1/cases/{target.id}/attachment",
        params={"uri": "s3://mock-bucket/../../etc/passwd"},
        headers=hdr,
    )
    assert traversal.status_code == 404

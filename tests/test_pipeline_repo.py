"""流水线接仓储集成测试：Case 落库 Postgres（连不上自动 skip）。

场景覆盖：
- 自动执行成功 → DB 中 closed + verdict + 证据链
- 重复事件 → 幂等（单行，不重复）
- 无订单号 → DB 中 escalated + handoff.error
- 高风险 → DB 中 awaiting_human + risk_band

注意：asyncpg 连接绑定事件循环，全部 DB 操作走模块级共享 loop。
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any

import pytest
from asda_core.config import Settings
from asda_core.enums import CaseStatus, RiskBand
from asda_pipeline import Pipeline
from asda_repo import CaseRepository, apply_migrations, create_engine, create_session_factory
from sqlalchemy import text

from tests.fakes import FakeLLM, FakePorts, make_event

CRACKED_MSG = (
    "Hi, I received the phone case yesterday and it arrived broken - there is a crack "
    "on the top corner. See photo attached. Can you send me a replacement?"
)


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
            # 依赖顺序清理：actions/human_reviews 引用 cases，evidence 属于 cases
            await conn.execute(text("DELETE FROM actions"))
            await conn.execute(text("DELETE FROM human_reviews"))
            await conn.execute(text("DELETE FROM audit_logs"))
            await conn.execute(text("DELETE FROM evidence"))
            await conn.execute(text("DELETE FROM cases"))

    run(loop, _clean())


def _settings() -> Settings:
    return Settings(_env_file=None)


def test_auto_execute_case_persisted(repo: CaseRepository, loop):
    """破损自动补发 → closed 落库：状态/判定/证据链。"""
    ports = FakePorts()
    pipeline = Pipeline(ports=ports, llm=FakeLLM(), settings=_settings(), repo=repo)
    state = run(
        loop,
        pipeline.run(
            make_event(
                text=CRACKED_MSG,
                order_hint="113-1234567-8901234",
                attachments=[{"type": "image", "uri": "s3://mock/cracked.jpg", "sha256": "h1"}],
            )
        ),
    )

    assert state["case"].status == CaseStatus.CLOSED
    db_case = run(loop, repo.get(state["case"].id))
    assert db_case is not None
    assert db_case.status == CaseStatus.CLOSED
    assert db_case.risk_band == RiskBand.GREEN
    assert db_case.verdict is not None
    assert db_case.verdict.liability.value == "seller"
    assert db_case.verdict.suggested_action == "replacement"
    assert db_case.order_number == "113-1234567-8901234"
    # 证据链：消息 + 订单快照 + 物流 + 政策引用（R5 命中带 citation）
    types = {e.evidence_type.value for e in db_case.evidence}
    assert "message_text" in types and "order_snapshot" in types and "logistics_event" in types


def test_duplicate_event_idempotent_single_row(repo: CaseRepository, loop):
    """同一 (store, channel, ref) 事件重复推送 → 只落一行。"""
    ports = FakePorts()
    pipeline = Pipeline(ports=ports, llm=FakeLLM(), settings=_settings(), repo=repo)
    event = make_event(text=CRACKED_MSG, order_hint="113-1234567-8901234",
                       attachments=[{"type": "image", "uri": "s3://mock/cracked.jpg", "sha256": "h1"}])
    first = run(loop, pipeline.run(event))
    second = run(loop, pipeline.run(event))

    assert first["case"].id == second["case"].id
    all_cases = run(loop, repo.list())
    assert len(all_cases) == 1


def test_no_order_escalated_persisted_with_handoff(repo: CaseRepository, loop):
    """无订单号 → escalated + handoff.error 落库。"""
    ports = FakePorts()
    pipeline = Pipeline(ports=ports, llm=FakeLLM(), settings=_settings(), repo=repo)
    state = run(loop, pipeline.run(make_event(text="Bonjour, je n'ai jamais recu mon colis.")))

    assert state["case"].status == CaseStatus.ESCALATED
    db_case = run(loop, repo.get(state["case"].id))
    assert db_case is not None
    assert db_case.status == CaseStatus.ESCALATED
    assert db_case.handoff.get("error") == "order_not_found"


def test_high_risk_awaiting_human_persisted(repo: CaseRepository, loop):
    """高价值破损（$189 + 威胁差评）→ awaiting_human + risk_band 落库。"""
    ports = FakePorts()
    pipeline = Pipeline(ports=ports, llm=FakeLLM(), settings=_settings(), repo=repo)
    state = run(
        loop,
        pipeline.run(
            make_event(
                text=("This keyboard was already broken when it arrived. I want a full refund of $189 "
                      "or I will leave a 1-star review and file an A-to-Z claim."),
                order_hint="113-3344556-7890123",
                attachments=[{"type": "image", "uri": "s3://mock/blurry.jpg", "sha256": "h2"}],
                buyer={"a2z_count_90d": 0, "refund_rate_90d": 0.05},
            )
        ),
    )

    assert state["case"].status == CaseStatus.AWAITING_HUMAN
    db_case = run(loop, repo.get(state["case"].id))
    assert db_case is not None
    assert db_case.status == CaseStatus.AWAITING_HUMAN
    assert db_case.risk_band == RiskBand.RED
    assert db_case.handoff.get("suggested_action") in ("replacement", "escalate")
    # 未执行任何自动动作（无 refund/replacement 调用）
    assert ports.calls == []


def test_rule_miss_with_rag_passes_policy_chunks(repo: CaseRepository, loop, engine):
    """RAG 接入：规则未命中 → LLM 裁决器收到检索到的政策条款（非空）。"""
    from asda_rag import EmbeddingClient, PolicyRetriever, ingest_policies, load_policies_file
    from asda_repo import create_session_factory as _csf

    sf = _csf(engine)
    # 测试隔离：本测试用 hash 向量（无 key），先清空政策库避免与 demo 的真实 bge-m3 向量混存
    # （混合向量会导致 hash 查询相似度全低 → 检索 0 命中；不恢复，demo/test_rag 自会重建）
    async def _clear_policies() -> None:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM policy_chunks"))
            await conn.execute(text("DELETE FROM policy_documents"))
    run(loop, _clear_policies())
    embedder = EmbeddingClient(Settings(_env_file=None))
    run(loop, ingest_policies(sf, load_policies_file("data/fixtures/policies.json"), embedder))
    rag = PolicyRetriever(sf, embedder)

    ports = FakePorts()
    llm = FakeLLM()
    pipeline = Pipeline(ports=ports, llm=llm, settings=_settings(), repo=repo, rag=rag)
    # 规则未命中场景：消息用 a2z-3.2 政策内容（hash 向量检索可命中；不含破损/退货等信号关键词，避免新正则快路径命中）
    policies = load_policies_file("data/fixtures/policies.json")
    policy_text = next(p["content"] for p in policies if p["policy_id"] == "amz-us-a2z-3.2")
    state = run(
        loop,
        pipeline.run(
            make_event(text=policy_text, order_hint="113-1234567-8901234")
        ),
    )
    assert state["verdict"].source == "llm"
    assert llm.last_adjudicate_kwargs is not None
    chunks = llm.last_adjudicate_kwargs.get("policy_chunks", [])
    assert len(chunks) >= 1
    assert all({"policy_id", "content", "score"} <= set(c) for c in chunks)

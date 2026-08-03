"""RAG 政策检索集成测试：入库（幂等）+ 检索（过滤/阈值/隔离）（连不上 DB 自动 skip）。"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from datetime import date
from typing import Any
from uuid import uuid4

import pytest
from asda_core.config import Settings
from asda_rag import EmbeddingClient, PolicyRetriever, ingest_policies, load_policies_file
from asda_repo import apply_migrations, create_engine, create_session_factory
from asda_repo.orm import PolicyChunkORM, PolicyDocumentORM
from sqlalchemy import text

FIXTURES_POLICIES = "data/fixtures/policies.json"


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
def session_factory(engine):
    return create_session_factory(engine)


@pytest.fixture(autouse=True)
def clean_policies(engine, loop):
    async def _clean() -> None:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM policy_chunks"))
            await conn.execute(text("DELETE FROM policy_documents"))
            # 注意：不在这里恢复政策库——scripts/demo.py 会自动检查并幂等入库（真实 embedding）。
            # 若在测试里用 hash 向量恢复，会污染库（真实检索时相似度全低 → RAG 0 命中）。

    run(loop, _clean())  # 测试前清空（避免与其他测试/手工入库的数据冲突）
    yield
    run(loop, _clean())


def make_retriever(session_factory, **kw) -> PolicyRetriever:
    embedder = EmbeddingClient(Settings(_env_file=None))  # 无 key → hash 向量
    return PolicyRetriever(session_factory, embedder, **kw)


def test_ingest_and_idempotent(loop, session_factory):
    policies = load_policies_file(FIXTURES_POLICIES)
    embedder = EmbeddingClient(Settings(_env_file=None))

    first = run(loop, ingest_policies(session_factory, policies, embedder))
    second = run(loop, ingest_policies(session_factory, policies, embedder))

    assert first == len(policies)  # 6 条全部新增
    assert second == 0  # 幂等：重复入库不新增

    async def count() -> tuple[int, int]:
        async with session_factory() as session:
            docs = len((await session.execute(text("SELECT id FROM policy_documents"))).fetchall())
            chunks = len((await session.execute(text("SELECT id FROM policy_chunks"))).fetchall())
            return docs, chunks

    docs, chunks = run(loop, count())
    assert docs == len(policies)
    assert chunks == len(policies)  # 一条政策一个 chunk


def test_retrieve_same_content_top_hit(loop, session_factory):
    policies = load_policies_file(FIXTURES_POLICIES)
    embedder = EmbeddingClient(Settings(_env_file=None))
    run(loop, ingest_policies(session_factory, policies, embedder))
    retriever = make_retriever(session_factory)

    # 用条款内容本身作为查询：hash 向量自相似度最高
    target = policies[0]  # amz-us-return-5.1
    hits = run(loop, retriever.retrieve(target["content"], marketplace="amazon_us"))

    assert len(hits) >= 1
    assert hits[0]["policy_id"] == target["policy_id"]
    assert hits[0]["score"] >= 0.99  # 同内容（阈值 0.72 以上）
    assert {"policy_id", "chunk_id", "content", "score"} <= set(hits[0])


def test_retrieve_marketplace_isolated(loop, session_factory):
    policies = load_policies_file(FIXTURES_POLICIES)
    embedder = EmbeddingClient(Settings(_env_file=None))
    run(loop, ingest_policies(session_factory, policies, embedder))
    retriever = make_retriever(session_factory)

    # amazon_de 查询绝不返回 amazon_us 条款（硬过滤，与向量无关）
    hits = run(loop, retriever.retrieve("return policy", marketplace="amazon_de"))
    assert all(h["policy_id"].startswith("amz-de") for h in hits)


def test_retrieve_threshold_filters_unrelated(loop, session_factory):
    policies = load_policies_file(FIXTURES_POLICIES)
    embedder = EmbeddingClient(Settings(_env_file=None))
    run(loop, ingest_policies(session_factory, policies, embedder))
    retriever = make_retriever(session_factory)

    # 无关查询：hash 向量相似度 ~0 → 低于阈值 → 空（不硬凑条款 → 上游转人工）
    hits = run(loop, retriever.retrieve("quantum physics of pasta cooking", marketplace="amazon_us"))
    assert hits == []


def test_retrieve_excludes_expired_policy(loop, session_factory, engine):
    policies = load_policies_file(FIXTURES_POLICIES)
    embedder = EmbeddingClient(Settings(_env_file=None))
    run(loop, ingest_policies(session_factory, policies, embedder))
    retriever = make_retriever(session_factory)

    # 插入一条已过期条款
    async def add_expired() -> None:
        async with session_factory() as session:
            async with session.begin():
                doc = PolicyDocumentORM(
                    id=uuid4(), policy_id="amz-us-expired-1", marketplace="amazon_us",
                    doc_type="return_policy", category=None, version=1,
                    content="Old expired policy about returns.",
                    effective_from=date(2020, 1, 1), effective_to=date(2020, 12, 31),
                )
                session.add(doc)
                await session.flush()
                session.add(PolicyChunkORM(
                    id=uuid4(), document_id=doc.id, chunk_index=0,
                    content=doc.content, embedding=(await embedder.embed([doc.content]))[0],
                ))

    run(loop, add_expired())
    hits = run(loop, retriever.retrieve("Old expired policy about returns.", marketplace="amazon_us"))
    assert all(h["policy_id"] != "amz-us-expired-1" for h in hits)


def test_embedding_client_uses_langchain_with_key():
    """有 key → LangChain OpenAIEmbeddings 初始化（不触网）；无 key → hash 降级。"""
    from asda_rag.embed import EmbeddingClient as EC

    with_key = EC(Settings(_env_file=None, llm_api_key="sk-test", llm_base_url="https://api.deepseek.com"))
    assert with_key._embeddings is not None
    assert with_key._embeddings.model == "text-embedding-3-small"

    no_key = EC(Settings(_env_file=None, llm_api_key=""))
    assert no_key._embeddings is None
    vec = asyncio.run(no_key.embed(["hello"]))  # 纯本地降级，独立事件循环即可
    assert len(vec[0]) == EC.EMBED_DIM


def test_hash_embed_deterministic_and_normalized():
    from asda_rag.embed import EmbeddingClient as EC

    a = EC._hash_embed("same text")
    b = EC._hash_embed("same text")
    c = EC._hash_embed("other text")
    assert a == b  # 确定性
    assert a != c
    norm = sum(x * x for x in a) ** 0.5
    assert abs(norm - 1.0) < 0.01  # 近似归一化（余弦相似度可比）


def test_embedding_failure_falls_back_to_hash(caplog):
    """embedding API 失败 → 降级 hash 向量（流水线不崩，检索低于阈值转人工）。"""
    from asda_rag.embed import EmbeddingClient as EC

    client = EC(Settings(_env_file=None, llm_api_key="sk-test"))
    assert client._embeddings is not None

    async def boom(texts):
        raise RuntimeError("simulated embedding failure")

    object.__setattr__(client._embeddings, "aembed_documents", boom)  # pydantic 模型用 object 级赋值
    vec = asyncio.run(client.embed(["hello"]))
    assert len(vec[0]) == EC.EMBED_DIM  # hash 向量兜底
    assert vec[0] == EC._hash_embed("hello")

"""政策入库：policies.json → policy_documents + policy_chunks（pgvector）。

幂等：按 policy_id 唯一键，已存在则跳过（重复 ingest 不产生重复）。
chunk 策略：当前政策条目一条一个 chunk（mock 政策较短）；真实长政策后续按段落切分。
"""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import uuid4

from asda_repo.orm import PolicyChunkORM, PolicyDocumentORM
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from asda_rag.embed import EmbeddingClient


async def ingest_policies(
    session_factory: async_sessionmaker[AsyncSession],
    policies: list[dict[str, Any]],
    embedder: EmbeddingClient,
) -> int:
    """入库政策条款，返回新增条数（幂等：policy_id 已存在则跳过）。"""
    inserted = 0
    for p in policies:
        if "_说明" in p or "_template" in p:
            continue  # 模板/说明条目跳过，防误入库
        policy_id = p["policy_id"]
        # 查询 + 写入同一事务（避免嵌套 begin）
        async with session_factory() as session:
            async with session.begin():
                exists = (
                    await session.execute(select(PolicyDocumentORM).where(PolicyDocumentORM.policy_id == policy_id))
                ).scalar_one_or_none()
                if exists is not None:
                    continue  # 幂等：已存在跳过（空事务回滚）
                doc = PolicyDocumentORM(
                    id=uuid4(),
                    policy_id=policy_id,
                    marketplace=p["marketplace"],
                    doc_type=p["doc_type"],
                    category=p.get("category"),
                    version=p["version"],
                    content=p["content"],
                    effective_from=date.fromisoformat(p["effective_from"]),
                    effective_to=date.fromisoformat(p["effective_to"]) if p.get("effective_to") else None,
                )
                session.add(doc)
                await session.flush()  # doc 先落库（FK 顺序），再插 chunk
                vectors = await embedder.embed([p["content"]])
                chunk = PolicyChunkORM(
                    id=uuid4(),
                    document_id=doc.id,
                    chunk_index=0,
                    content=p["content"],
                    embedding=vectors[0],
                )
                session.add(chunk)
            inserted += 1
    return inserted


def load_policies_file(path: str) -> list[dict[str, Any]]:
    """读取政策 JSON 文件（data/fixtures/policies.json 同构）。"""
    import json

    with open(path, encoding="utf-8") as f:
        return json.load(f)

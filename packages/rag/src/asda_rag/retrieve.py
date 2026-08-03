"""政策语义检索：pgvector 余弦相似度 top-k，仅返回当前生效版本（IMPLEMENTATION.md §6.4）。

过滤条件：
- marketplace 隔离（amazon_us 查不到 amazon_de 条款）
- 类目规则：category 精确匹配或通用条款（category IS NULL）
- 生效期：effective_from <= today <= effective_to（NULL = 永久有效）
- 阈值：score >= threshold（默认 0.72，命中不足由上游转人工——不硬凑）
"""

from __future__ import annotations

from datetime import date
from typing import Any

from asda_repo.orm import PolicyChunkORM, PolicyDocumentORM
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from asda_rag.embed import EmbeddingClient

DEFAULT_THRESHOLD = 0.72
DEFAULT_TOP_K = 5


class PolicyRetriever:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        embedder: EmbeddingClient,
        threshold: float = DEFAULT_THRESHOLD,
        top_k: int = DEFAULT_TOP_K,
    ) -> None:
        self._sf = session_factory
        self._embedder = embedder
        self.threshold = threshold
        self.top_k = top_k

    async def retrieve(
        self,
        query: str,
        *,
        marketplace: str,
        category: str | None = None,
    ) -> list[dict[str, Any]]:
        """检索政策条款，返回 [{chunk_id, policy_id, content, score}]，按相似度降序。"""
        if not query.strip():
            return []
        query_vec = (await self._embedder.embed([query]))[0]

        async with self._sf() as session:
            stmt = (
                select(
                    PolicyChunkORM.id,
                    PolicyDocumentORM.policy_id,
                    PolicyChunkORM.content,
                    PolicyChunkORM.embedding.cosine_distance(query_vec).label("distance"),
                )
                .join(PolicyDocumentORM, PolicyChunkORM.document_id == PolicyDocumentORM.id)
                .where(
                    PolicyDocumentORM.marketplace == marketplace,
                    or_(PolicyDocumentORM.category == category, PolicyDocumentORM.category.is_(None)),
                    PolicyDocumentORM.effective_from <= date.today(),
                    or_(PolicyDocumentORM.effective_to.is_(None), PolicyDocumentORM.effective_to >= date.today()),
                )
                .order_by("distance")
                .limit(self.top_k)
            )
            rows = (await session.execute(stmt)).all()

        results = [
            {
                "chunk_id": str(r.id),
                "policy_id": r.policy_id,
                "content": r.content,
                "score": round(1.0 - r.distance, 4),
            }
            for r in rows
        ]
        # 阈值过滤：命中不足返回空，上游转人工（不硬凑条款）
        return [r for r in results if r["score"] >= self.threshold]

    async def get_by_policy_id(self, policy_id: str) -> str | None:
        """按政策 ID 取当前版本原文（规则引擎引用的条款不在检索结果里，需要直接查库）。"""
        async with self._sf() as session:
            row = (
                await session.execute(
                    select(PolicyDocumentORM.content).where(PolicyDocumentORM.policy_id == policy_id)
                )
            ).first()
            return row[0] if row else None

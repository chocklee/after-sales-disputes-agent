"""文本向量化：OpenAI 兼容 embeddings API；无 key 时降级为确定性 hash 向量。

hash 向量（sha256 派生）保证无 key 环境（开发/测试）全链路可跑，
语义弱但机制完整（同文本自相似度最高，检索排序可测）。
有 key 时自动用真实 embedding（ASDA_LLM_EMBEDDING_MODEL，默认 text-embedding-3-small）。
"""

from __future__ import annotations

import hashlib
from typing import Any

from asda_core.config import Settings


class EmbeddingClient:
    EMBED_DIM = 1536  # text-embedding-3-small 维度（兼容端点多为 1024/1536，hash 侧固定 1536）

    def __init__(self, settings: Settings) -> None:
        self._model = settings.llm_embedding_model
        self._client: Any = None
        if settings.llm_api_key:
            from openai import AsyncOpenAI

            self._client = AsyncOpenAI(
                api_key=settings.llm_api_key,
                base_url=settings.llm_base_url or None,
            )

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if self._client is not None:
            resp = await self._client.embeddings.create(model=self._model, input=texts)
            return [d.embedding for d in resp.data]
        return [self._hash_embed(t) for t in texts]

    @staticmethod
    def _hash_embed(text: str, dim: int = EMBED_DIM) -> list[float]:
        """确定性伪向量：sha256 派生并做近似归一化。"""
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        norm = dim**0.5
        return [((digest[i % 32] ^ ((i * 31) % 256)) / 255.0 * 2 - 1) / norm for i in range(dim)]

"""文本向量化：LangChain 统一 embeddings（与 LLM 主客户端同一生态）。

有 key（ASDA_LLM_API_KEY）→ langchain-openai OpenAIEmbeddings（支持 OpenAI 兼容端点，
base_url 配置，见 ASDA_LLM_BASE_URL / ASDA_LLM_EMBEDDING_MODEL）；
无 key → 降级为确定性 hash 向量（开发/测试全链路可跑，语义弱但机制完整）。
"""

from __future__ import annotations

import hashlib
from typing import Any

from asda_core.config import Settings


class EmbeddingClient:
    EMBED_DIM = 1536  # text-embedding-3-small 维度（hash 侧固定 1536）

    def __init__(self, settings: Settings) -> None:
        self._model = settings.llm_embedding_model
        self._embeddings: Any = None
        if settings.llm_api_key:
            from langchain_openai import OpenAIEmbeddings
            from pydantic import SecretStr

            self._embeddings = OpenAIEmbeddings(
                model=self._model,
                api_key=SecretStr(settings.llm_api_key),
                base_url=settings.llm_base_url or None,
            )

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if self._embeddings is not None:
            return await self._embeddings.aembed_documents(texts)
        return [self._hash_embed(t) for t in texts]

    @staticmethod
    def _hash_embed(text: str, dim: int = EMBED_DIM) -> list[float]:
        """确定性伪向量：sha256 派生 + L2 归一化（余弦相似度/阈值可比）。"""
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        raw = [((digest[i % 32] ^ ((i * 31) % 256)) / 255.0 * 2 - 1) for i in range(dim)]
        norm = sum(x * x for x in raw) ** 0.5
        if norm == 0:
            return raw
        return [x / norm for x in raw]

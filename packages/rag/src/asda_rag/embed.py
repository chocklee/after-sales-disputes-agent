"""文本向量化：LangChain 统一 embeddings（与 LLM 主客户端同一生态）。

有 key（ASDA_LLM_API_KEY）→ langchain-openai OpenAIEmbeddings（支持 OpenAI 兼容端点，
base_url 配置，见 ASDA_LLM_BASE_URL / ASDA_LLM_EMBEDDING_MODEL）；
无 key → 降级为确定性 hash 向量（开发/测试全链路可跑，语义弱但机制完整）。
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any

from asda_core.config import Settings

logger = logging.getLogger("asda.rag.embed")


class EmbeddingClient:
    EMBED_DIM = 1024  # 本地环境 bge-m3 维度（hash 降级侧固定；换 embedding 模型需同步 DB vector 维度）

    def __init__(self, settings: Settings) -> None:
        self._model = settings.llm_embedding_model
        self._embeddings: Any = None
        if settings.llm_api_key:
            from langchain_openai import OpenAIEmbeddings
            from pydantic import SecretStr

            # embedding 独立端点优先（DeepSeek 等主模型供应商无 embeddings API 时
            # 可单独指向硅基流动/智谱/OpenAI；留空回退主 LLM 端点）
            base_url = settings.llm_embedding_base_url or settings.llm_base_url
            self._embeddings = OpenAIEmbeddings(
                model=self._model,
                api_key=SecretStr(settings.llm_api_key),
                base_url=base_url or None,
            )

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if self._embeddings is not None:
            try:
                return await self._embeddings.aembed_documents(texts)
            except Exception as e:  # noqa: BLE001 —— embedding 失败不阻断流水线：
                # 降级 hash 向量 → 检索结果低于阈值 → 无政策引用 → 转人工（比崩溃安全）
                logger.warning("embedding API 调用失败，降级 hash 向量: %s", e)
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

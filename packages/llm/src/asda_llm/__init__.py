"""LLM 客户端包：LangChain 统一客户端（默认）+ OpenAI 兼容直连（可选）。

- LangChainLLMClient（ASDA_LLM_PROVIDER=langchain，默认）：with_structured_output 结构化输出绑定
- LLMClient（ASDA_LLM_PROVIDER=openai）：OpenAI 兼容端点轻量直连
- build_llm_client：按配置返回实现（下游流水线只依赖 LLMPorts 协议，切换零改动）
"""

from asda_llm.client import (
    LLMClient,
    LLMError,
    LLMOutputError,
    build_llm_client,
    sha256_cache_key,
)
from asda_llm.pii import redact_pii

__all__ = [
    "LLMClient",
    "LLMError",
    "LLMOutputError",
    "build_llm_client",
    "redact_pii",
    "sha256_cache_key",
]

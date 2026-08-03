"""LLM 客户端配置测试：多供应商（base_url）、视觉模型隔离、LangChain 切换。"""

import asyncio

import pytest
from asda_core.config import Settings
from asda_core.models import Verdict
from asda_llm import LLMClient, LLMError, build_llm_client
from asda_llm.langchain_client import LangChainLLMClient


def test_client_requires_api_key():
    with pytest.raises(LLMError):
        LLMClient(Settings(_env_file=None, llm_api_key=""))


def test_client_accepts_openai_compatible_base_url():
    """换供应商：DeepSeek/Qwen/GLM/Kimi/OpenRouter/本地 vLLM 只需配 base_url。"""
    client = LLMClient(
        Settings(
            llm_api_key="sk-test",
            llm_model="deepseek-chat",
            llm_base_url="https://api.deepseek.com",
        )
    )
    assert client._model == "deepseek-chat"
    assert str(client._client.base_url).rstrip("/") == "https://api.deepseek.com"


def test_vision_model_falls_back_to_main():
    client = LLMClient(Settings(_env_file=None, llm_api_key="sk-test", llm_model="deepseek-chat"))
    assert client._vision_model == "deepseek-chat"


def test_vision_model_override():
    """主模型无视觉（DeepSeek）时，图片分析可独立指向视觉模型。"""
    client = LLMClient(
        Settings(_env_file=None, llm_api_key="sk-test", llm_model="deepseek-chat", llm_vision_model="qwen-vl-max")
    )
    assert client._model == "deepseek-chat"
    assert client._vision_model == "qwen-vl-max"


def test_parse_json_tolerates_markdown_fence():
    from asda_llm.client import LLMClient as C

    assert C._parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert C._parse_json('{"a": 1}') == {"a": 1}


# ---------- LangChain 统一客户端 ----------

def test_langchain_client_requires_api_key():
    with pytest.raises(LLMError):
        LangChainLLMClient(Settings(_env_file=None, llm_api_key=""))


def test_langchain_client_constructs_with_base_url():
    """LangChain 客户端同样支持 OpenAI 兼容端点（DeepSeek/Qwen/...）。"""
    client = LangChainLLMClient(
        Settings(
            llm_api_key="sk-test",
            llm_model="deepseek-chat",
            llm_base_url="https://api.deepseek.com",
            llm_vision_model="qwen-vl-max",
        )
    )
    assert client._chat.model_name == "deepseek-chat"
    assert "api.deepseek.com" in str(client._chat.openai_api_base)
    assert client._vision_chat.model_name == "qwen-vl-max"


def test_build_llm_client_switches_by_provider():
    """ASDA_LLM_PROVIDER: langchain（默认统一客户端）| openai（兼容直连）。"""
    direct = build_llm_client(Settings(_env_file=None, llm_api_key="sk-test", llm_provider="openai"))
    unified = build_llm_client(Settings(_env_file=None, llm_api_key="sk-test", llm_provider="langchain"))
    assert isinstance(direct, LLMClient)
    assert isinstance(unified, LangChainLLMClient)


def test_default_provider_is_langchain():
    """未配置 ASDA_LLM_PROVIDER 时默认走 LangChain 统一客户端。"""
    default = build_llm_client(Settings(_env_file=None, llm_api_key="sk-test"))
    assert isinstance(default, LangChainLLMClient)


def test_langchain_adjudicate_forces_source_llm():
    """回归：with_structured_output 会把 Verdict.source 暴露给模型（可能填 rule），
    导致 LLM 判定显示成规则引擎；adjudicate 必须强制标记 source=llm。"""

    class _FakeChat:
        def with_structured_output(self, schema):
            return self

        async def ainvoke(self, messages):
            # 模拟模型把 source 填成 rule（本 bug 的触发场景）
            return Verdict(issue_type="damaged", liability="seller", confidence=0.8,
                           suggested_action="refund", source="rule")

    client = LangChainLLMClient.__new__(LangChainLLMClient)  # 绕过 API key 检查
    client._chat = _FakeChat()
    client._prompts = {"adjudicate": "you are an adjudicator"}
    verdict = asyncio.run(client.adjudicate(
        marketplace="amazon_us", buyer_message_en="broken", order_summary={},
        logistics_summary={}, image_analyses=[], policy_chunks=[], auto_refund_limit=50.0,
    ))
    assert verdict.source == "llm"
    assert verdict.issue_type.value == "damaged"

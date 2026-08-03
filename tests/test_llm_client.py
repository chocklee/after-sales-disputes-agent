"""LLM 客户端配置测试：多供应商（base_url）与视觉模型隔离。"""

import pytest
from asda_core.config import Settings
from asda_llm import LLMClient, LLMError


def test_client_requires_api_key():
    with pytest.raises(LLMError):
        LLMClient(Settings(llm_api_key=""))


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
    client = LLMClient(Settings(llm_api_key="sk-test", llm_model="deepseek-chat"))
    assert client._vision_model == "deepseek-chat"


def test_vision_model_override():
    """主模型无视觉（DeepSeek）时，图片分析可独立指向视觉模型。"""
    client = LLMClient(
        Settings(llm_api_key="sk-test", llm_model="deepseek-chat", llm_vision_model="qwen-vl-max")
    )
    assert client._model == "deepseek-chat"
    assert client._vision_model == "qwen-vl-max"


def test_parse_json_tolerates_markdown_fence():
    from asda_llm.client import LLMClient as C

    assert C._parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert C._parse_json('{"a": 1}') == {"a": 1}

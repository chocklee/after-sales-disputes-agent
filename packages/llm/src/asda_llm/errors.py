"""LLM 异常：与客户端实现解耦，供所有 LLM 组件共享。

上游策略：裁决失败 → 转人工，绝不静默降级。
"""


class LLMError(RuntimeError):
    """LLM 调用/解析失败。上游策略：裁决失败 → 转人工。"""


class LLMOutputError(LLMError):
    """LLM 返回不符合 schema。"""

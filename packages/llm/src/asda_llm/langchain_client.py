"""LangChain 统一客户端（可选实现）：用 ChatOpenAI + with_structured_output 接入多供应商。

与 LLMClient（OpenAI 兼容直连）并存，通过 ASDA_LLM_PROVIDER=langchain 切换：
- 同一入口支持 OpenAI 兼容端点（DeepSeek/Qwen/GLM/Kimi/vLLM，base_url 配置）
- 结构化输出绑定 pydantic 模型（Verdict），各家响应格式差异由 LangChain 内部处理
- 若要 Anthropic/Gemini 原生：换用 ChatAnthropic/ChatGoogleGenerativeAI（langchain-* 集成包），
  本类内部实现不变（仅模型构造处不同）

注意：真实调用需要 API key；结构化输出依赖模型对 function calling 的支持
（主流模型与兼容端点均支持）。
"""

from __future__ import annotations

import base64
import json
from typing import Any

from asda_core.config import Settings
from asda_core.models import Verdict
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field, SecretStr

from asda_llm.client import LLMError  # 与直连客户端共享同一异常（上游捕获逻辑一致）


class _ImageAnalysisOut(BaseModel):
    """图片分析结构化输出（与 asda_pipeline.evidence.ImageAnalysis 字段对齐）。"""

    has_damage: bool
    damage_type: str | None = None
    damage_severity: str | None = None
    package_damage_visible: bool = False
    confidence: float = Field(ge=0.0, le=1.0)
    summary_en: str = ""


class _ExtractionOut(BaseModel):
    order_numbers: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)


ADJUDICATE_SYSTEM_PROMPT = """你是亚马逊多站点资深售后合规专员。只依据提供的证据与政策条款判定，禁止臆测、禁止编造政策。
规则：
1. 每个判定必须引用至少一条政策条款(policy_id)；无法引用时 confidence=0 且 needs_human=true
2. 只区分 buyer/seller/carrier/undetermined 四种责任
3. 买家威胁差评、要求额外补偿时 needs_human=true"""

IMAGE_ANALYSIS_PROMPT = "你是运输损坏鉴定员。判断图片中商品/外包装是否存在运输破损。无法判断时 confidence 必须 < 0.5。"

EXTRACT_ORDER_PROMPT = "从买家消息中抽取亚马逊订单号（格式 123-1234567-1234567）。找不到输出空数组。"


class LangChainLLMClient:
    """LangChain 统一客户端。构造需要 Settings（ASDA_LLM_API_KEY）。"""

    def __init__(self, settings: Settings) -> None:
        if not settings.llm_api_key:
            raise LLMError("ASDA_LLM_API_KEY 未配置：LLM 需要真实 API key（可在 .env 设置）")
        self._chat = ChatOpenAI(
            model=settings.llm_model,
            api_key=SecretStr(settings.llm_api_key),
            base_url=settings.llm_base_url or None,
            temperature=0,
        )
        self._vision_chat = ChatOpenAI(
            model=settings.llm_vision_model or settings.llm_model,
            api_key=SecretStr(settings.llm_api_key),
            base_url=settings.llm_base_url or None,
            temperature=0,
        )

    # ---------- 裁决（结构化输出绑定 Verdict） ----------

    async def adjudicate(
        self,
        *,
        marketplace: str,
        buyer_message_en: str,
        order_summary: dict[str, Any],
        logistics_summary: dict[str, Any],
        image_analyses: list[dict[str, Any]],
        policy_chunks: list[dict[str, str]],
        auto_refund_limit: float,
    ) -> Verdict:
        user = {
            "店铺市场": marketplace,
            "买家消息(英译)": buyer_message_en,
            "订单摘要": order_summary,
            "物流分析": logistics_summary,
            "图片分析": image_analyses,
            "政策条款": policy_chunks,
            "自动退款上限": auto_refund_limit,
        }
        structured = self._chat.with_structured_output(Verdict)
        result = await structured.ainvoke(
            [
                SystemMessage(content=ADJUDICATE_SYSTEM_PROMPT),
                HumanMessage(content=json.dumps(user, ensure_ascii=False)),
            ]
        )
        if not isinstance(result, Verdict):
            raise LLMError(f"裁决结构化输出类型异常: {type(result)}")
        return result

    # ---------- 图片分析 ----------

    async def analyze_image(self, image_bytes: bytes) -> dict[str, Any]:
        b64 = base64.b64encode(image_bytes).decode()
        structured = self._vision_chat.with_structured_output(_ImageAnalysisOut)
        result = await structured.ainvoke(
            [
                SystemMessage(content=IMAGE_ANALYSIS_PROMPT),
                HumanMessage(
                    content=[
                        {"type": "text", "text": "分析这张商品照片是否存在运输破损。"},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    ]
                ),
            ]
        )
        if not isinstance(result, _ImageAnalysisOut):
            raise LLMError(f"图片分析结构化输出类型异常: {type(result)}")
        return result.model_dump()

    # ---------- 翻译 ----------

    async def translate(self, text: str, target_lang: str = "en") -> str:
        if not text or text.strip() == "":
            return text
        resp = await self._chat.ainvoke(
            [
                SystemMessage(content=f"你是电商客服翻译。把买家消息翻译成{target_lang}，只输出译文本身，不要解释。"),
                HumanMessage(content=text),
            ]
        )
        return str(resp.content).strip()

    # ---------- 实体抽取兜底 ----------

    async def extract_order(self, text: str) -> dict[str, Any]:
        structured = self._chat.with_structured_output(_ExtractionOut)
        result = await structured.ainvoke(
            [
                SystemMessage(content=EXTRACT_ORDER_PROMPT),
                HumanMessage(content=text),
            ]
        )
        if not isinstance(result, _ExtractionOut):
            raise LLMError(f"抽取结构化输出类型异常: {type(result)}")
        return result.model_dump()

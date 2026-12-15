"""LangChain 统一客户端（默认实现）：用 ChatOpenAI + with_structured_output 接入多供应商。

与 LLMClient（OpenAI 兼容直连）并存，通过 ASDA_LLM_PROVIDER 切换：
- langchain（默认）：本类，结构化输出绑定 pydantic 模型
- openai：兼容直连（轻量，兼容端不支持 function calling 时可选）

System prompt 全部来自 PromptStore（ASDA_PROMPTS_DIR，默认 data/prompts/），
不在代码中硬编码——改 prompt 只改 .md 文件，随评估集回归。
若要 Anthropic/Gemini 原生：换用 ChatAnthropic/ChatGoogleGenerativeAI（langchain-* 集成包），
本类内部实现不变（仅模型构造处不同）。

注意：真实调用需要 API key；结构化输出依赖模型对 function calling 的支持。
"""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any

from asda_core import (
    DailyTokenBudget,
    build_trace_callbacks,
    get_logger,
    guard_prompt,
    metrics,
    request_id_var,
)
from asda_core.config import Settings
from asda_core.models import Verdict
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field, SecretStr

from asda_llm.client import guess_image_mime
from asda_llm.errors import LLMError
from asda_llm.pii import redact_pii
from asda_llm.prompts import PromptStore

_MARKDOWN_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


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


class _SignalsOut(BaseModel):
    """意图信号抽取输出（正则未命中的 LLM 兜底）。"""

    reports_lost: bool = False
    reports_damage: bool = False
    wants_return: bool = False
    address_error: bool = False
    refused: bool = False
    threatens_review: bool = False
    issue_hint: str = ""


class _PolicyQueryOut(BaseModel):
    """政策检索 query 提炼输出。"""

    query: str = ""
    category_hint: str | None = None


class _TrackingFixOut(BaseModel):
    """未知物流事件归一化输出（单条）。"""

    index: int
    event_type: str
    reason: str = ""


class _TrackingFixBatchOut(BaseModel):
    """未知物流事件归一化输出（批次）。"""

    results: list[_TrackingFixOut] = Field(default_factory=list)


class LangChainLLMClient:
    """LangChain 统一客户端。构造需要 Settings（ASDA_LLM_API_KEY）。"""

    def __init__(self, settings: Settings, prompts: PromptStore | None = None) -> None:
        if not settings.llm_api_key:
            raise LLMError("ASDA_LLM_API_KEY 未配置：LLM 需要真实 API key（可在 .env 设置）")
        self._pii_redaction = settings.llm_pii_redaction
        self._prompt_guard_mode = settings.prompt_guard_mode
        self._langfuse_enabled = settings.langfuse_enabled
        self._otel_enabled = settings.otel_enabled
        self._token_budget = DailyTokenBudget(settings.daily_token_budget)
        self._chat = ChatOpenAI(
            model=settings.llm_model,
            api_key=SecretStr(settings.llm_api_key),
            base_url=settings.llm_base_url or None,
            temperature=0,
            timeout=settings.llm_timeout_s,
            max_retries=settings.llm_max_retries,
        )
        self._fallback_chat: ChatOpenAI | None = None
        if settings.llm_fallback_model:
            fb_key = settings.llm_fallback_api_key or settings.llm_api_key
            fb_url = settings.llm_fallback_base_url or settings.llm_base_url
            self._fallback_chat = ChatOpenAI(
                model=settings.llm_fallback_model,
                api_key=SecretStr(fb_key),
                base_url=fb_url or None,
                temperature=0,
                timeout=settings.llm_timeout_s,
                max_retries=settings.llm_max_retries,
            )
        self._vision_chat = ChatOpenAI(
            model=settings.llm_vision_model or settings.llm_model,
            api_key=SecretStr(settings.llm_api_key),
            base_url=settings.llm_base_url or None,
            temperature=0,
            timeout=settings.llm_timeout_s,
            max_retries=settings.llm_max_retries,
        )
        self._prompts = prompts or PromptStore(Path(settings.prompts_dir))

    def _safe_text(self, text: str) -> str:
        guarded = guard_prompt(text, getattr(self, "_prompt_guard_mode", "off"))
        return redact_pii(guarded) if getattr(self, "_pii_redaction", True) else guarded

    async def _ainvoke_chat(self, messages: list[Any], *, structured_schema: Any = None) -> Any:
        budget = getattr(self, "_token_budget", None)
        if budget is not None and budget.daily_limit > 0:
            est = sum(max(1, len(str(getattr(m, "content", ""))) // 4) for m in messages)
            budget.consume("default", est)

        callbacks = build_trace_callbacks(
            langfuse_enabled=bool(getattr(self, "_langfuse_enabled", False)),
            otel_enabled=bool(getattr(self, "_otel_enabled", False)),
            trace_id=request_id_var.get() or None,
        )
        primary = self._chat.with_structured_output(structured_schema) if structured_schema else self._chat
        try:
            if callbacks:
                return await primary.ainvoke(messages, config={"callbacks": callbacks})
            return await primary.ainvoke(messages)
        except Exception as primary_err:
            fallback_chat = getattr(self, "_fallback_chat", None)
            if fallback_chat is None:
                raise
            metrics.inc_security_event("llm_fallback")
            get_logger("asda.llm").warning(f"llm.fallback triggered after {type(primary_err).__name__}")
            fallback = fallback_chat.with_structured_output(structured_schema) if structured_schema else fallback_chat
            if callbacks:
                return await fallback.ainvoke(messages, config={"callbacks": callbacks})
            return await fallback.ainvoke(messages)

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
            "买家消息(英译)": self._safe_text(buyer_message_en),
            "订单摘要": order_summary,
            "物流分析": logistics_summary,
            "图片分析": image_analyses,
            "政策条款": policy_chunks,
            "自动退款上限": auto_refund_limit,
        }
        result = await self._ainvoke_chat(
            [
                SystemMessage(content=self._prompts.get("adjudicate")),
                HumanMessage(content=json.dumps(user, ensure_ascii=False)),
            ],
            structured_schema=Verdict,
        )
        if not isinstance(result, Verdict):
            raise LLMError(f"裁决结构化输出类型异常: {type(result)}")
        # source 不由模型决定：结构化输出会把 Verdict.source 暴露给 LLM（可能填 rule），
        # 本方法即 LLM 裁决，强制标记来源，避免"LLM 判定显示成规则引擎"。
        result.source = "llm"
        return result

    # ---------- 政策检索 query 提炼 ----------

    async def extract_policy_query(self, buyer_message_en: str, category: str | None = None) -> dict[str, Any]:
        """从买家消息提炼 RAG 检索词（不直接用原文检索，召回更准）。"""
        result = await self._ainvoke_chat(
            [
                SystemMessage(content=self._prompts.get("policy_query")),
                HumanMessage(
                    content=json.dumps(
                        {"买家消息": self._safe_text(buyer_message_en), "订单类目": category or "未知"},
                        ensure_ascii=False,
                    )
                ),
            ],
            structured_schema=_PolicyQueryOut,
        )
        if not isinstance(result, _PolicyQueryOut):
            raise LLMError(f"政策 query 提炼结构化输出类型异常: {type(result)}")
        return result.model_dump()

    # ---------- 未知物流事件归一化兜底 ----------

    async def normalize_tracking_events(self, raw_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """规则层覆盖不了的物流事件 → LLM 归一化（JSON 强约束）。"""
        result = await self._ainvoke_chat(
            [
                SystemMessage(content=self._prompts.get("tracking_normalize")),
                HumanMessage(content=json.dumps(raw_events, ensure_ascii=False)),
            ],
            structured_schema=_TrackingFixBatchOut,
        )
        if not isinstance(result, _TrackingFixBatchOut):
            raise LLMError(f"物流归一化结构化输出类型异常: {type(result)}")
        return [r.model_dump() for r in result.results]

    # ---------- 邮件回复生成 ----------

    async def draft_email_reply(self, buyer_message_en: str, context: str = "") -> str:
        """订单无法定位时的邮件自动回复（文本输出，非结构化）。"""
        result = await self._ainvoke_chat(
            [
                SystemMessage(content=self._prompts.get("email_reply")),
                HumanMessage(content=f"买家邮件：\n{self._safe_text(buyer_message_en)}\n\n背景：{context}"),
            ]
        )
        return str(result.content).strip()

    # ---------- 图片分析 ----------

    async def analyze_image(self, image_bytes: bytes) -> dict[str, Any]:
        b64 = base64.b64encode(image_bytes).decode()
        messages = [
            SystemMessage(content=self._prompts.get("image_analysis")),
            HumanMessage(
                content=[
                    {"type": "text", "text": "分析这张商品照片是否存在运输破损。"},
                    {"type": "image_url", "image_url": {"url": f"data:{guess_image_mime(image_bytes)};base64,{b64}"}},
                ]
            ),
        ]
        try:
            structured = self._vision_chat.with_structured_output(_ImageAnalysisOut)
            result = await structured.ainvoke(messages)
            if not isinstance(result, _ImageAnalysisOut):
                raise LLMError(f"图片分析结构化输出类型异常: {type(result)}")
            return result.model_dump()
        except Exception:
            # 视觉模型不支持 function calling / json mode（如 GLM-4.5V）→ 降级纯文本 + JSON 解析
            raw = await self._vision_chat.ainvoke(messages)
            data = self._parse_json(str(raw.content))
            return data

    @staticmethod
    def _parse_json(raw: str) -> dict[str, Any]:
        """解析 JSON，容忍 markdown 代码块围栏与 GLM box 标记（<|begin_of_box|>...<|end_of_box|>）。"""
        cleaned = _MARKDOWN_FENCE.sub("", raw).strip()
        # GLM 系列（如 GLM-4.5V）用 <|begin_of_box|>/<|end_of_box|> 包裹 JSON
        if "<|begin_of_box|>" in cleaned:
            cleaned = cleaned.split("<|begin_of_box|>", 1)[1].split("<|end_of_box|>", 1)[0].strip()
        data = json.loads(cleaned)
        if not isinstance(data, dict):
            raise LLMError("结构化输出不是 JSON 对象")
        return data

    # ---------- 翻译 ----------

    async def translate(self, text: str, target_lang: str = "en") -> str:
        if not text or text.strip() == "":
            return text
        resp = await self._ainvoke_chat(
            [
                SystemMessage(content=self._prompts.render("translate", target_lang=target_lang)),
                HumanMessage(content=self._safe_text(text)),
            ]
        )
        return str(resp.content).strip()

    # ---------- 意图信号抽取（正则兜底） ----------

    async def analyze_signals(self, text: str) -> dict[str, Any]:
        """正则未命中时的语义信号抽取（JSON 强约束）。"""
        result = await self._ainvoke_chat(
            [
                SystemMessage(content=self._prompts.get("signals")),
                HumanMessage(content=self._safe_text(text)),
            ],
            structured_schema=_SignalsOut,
        )
        if not isinstance(result, _SignalsOut):
            raise LLMError(f"信号抽取结构化输出类型异常: {type(result)}")
        return result.model_dump()

    # ---------- 实体抽取兜底 ----------

    async def extract_order(self, text: str) -> dict[str, Any]:
        result = await self._ainvoke_chat(
            [
                SystemMessage(content=self._prompts.get("extract_order")),
                HumanMessage(content=text),
            ],
            structured_schema=_ExtractionOut,
        )
        if not isinstance(result, _ExtractionOut):
            raise LLMError(f"抽取结构化输出类型异常: {type(result)}")
        return result.model_dump()

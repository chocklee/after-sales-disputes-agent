"""真实 LLM 客户端（OpenAI 兼容直连，可选实现）。

四个调用点（IMPLEMENTATION.md §8）：
- adjudicate:   裁决器（规则引擎未命中时），JSON Schema 强约束，temperature=0
- analyze_image: 图片破损分析（多模态）
- translate:     入站消息翻译（sha256 缓存防重复调用）
- extract_order: 实体抽取兜底层（正则未命中时）

System prompt 全部来自 PromptStore（ASDA_PROMPTS_DIR，默认 data/prompts/），
不在代码中硬编码——改 prompt 只改 .md 文件，随评估集回归。

供应商支持：
- OpenAI 官方（默认，ASDA_LLM_MODEL=gpt-4o 等）
- 任何 OpenAI 兼容端点：DeepSeek / 通义 Qwen / 智谱 GLM / Kimi / OpenRouter /
  本地 vLLM / Ollama 等 → 配置 ASDA_LLM_BASE_URL + ASDA_LLM_API_KEY + ASDA_LLM_MODEL
- 主模型无视觉时（如 DeepSeek 文本模型），图片分析可用 ASDA_LLM_VISION_MODEL 指定视觉模型

兼容性：部分端点不支持 response_format 参数 → 自动降级重试；
输出可能是 markdown 包裹的 JSON → 解析时剥离代码块围栏。

输出解析失败 → 抛 LLMOutputError（上游捕获后转人工，绝不静默降级）。
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from asda_core.config import Settings
from asda_core.enums import IssueType, Liability
from asda_core.models import PolicyCitation, Verdict
from openai import AsyncOpenAI

from asda_llm.errors import LLMError, LLMOutputError
from asda_llm.pii import redact_pii
from asda_llm.prompts import PromptStore


def guess_image_mime(data: bytes) -> str:
    """按文件魔数推断图片 MIME（真实附件可能是 jpg/png/webp 任意格式）。

    无法识别时默认 image/jpeg（OpenAI 兼容端点会按内容兜底解析）。
    """
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "image/gif"
    if data.startswith(b"BM"):
        return "image/bmp"
    return "image/jpeg"



_MARKDOWN_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


class LLMClient:
    """真实 LLM 客户端（OpenAI 兼容协议）。构造需要 Settings（ASDA_LLM_API_KEY）。"""

    def __init__(self, settings: Settings, prompts: PromptStore | None = None) -> None:
        if not settings.llm_api_key:
            raise LLMError("ASDA_LLM_API_KEY 未配置：LLM 需要真实 API key（可在 .env 设置）")
        self._pii_redaction = settings.llm_pii_redaction
        self._client = AsyncOpenAI(
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url or None,  # None = OpenAI 官方端点
            timeout=settings.llm_timeout_s,
            max_retries=settings.llm_max_retries,
        )
        self._model = settings.llm_model
        self._vision_model = settings.llm_vision_model or settings.llm_model
        self._prompts = prompts or PromptStore(Path(settings.prompts_dir))

    def _safe_text(self, text: str) -> str:
        return redact_pii(text) if self._pii_redaction else text

    # ---------- 裁决 ----------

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
        raw = await self._chat(self._prompts.get("adjudicate"), json.dumps(user, ensure_ascii=False))
        data = self._parse_json(raw)
        try:
            return Verdict(
                issue_type=IssueType(data["issue_type"]),
                liability=Liability(data["liability"]),
                confidence=float(data["confidence"]),
                policy_citations=[
                    PolicyCitation(policy_id=c["policy_id"], relevance=c.get("relevance", ""))
                    for c in data.get("policy_citations", [])
                ],
                suggested_action=data.get("suggested_action", "escalate"),
                needs_human=bool(data.get("needs_human", True)),
                reason_en=data.get("reason_en", ""),
                reason_zh=data.get("reason_zh", ""),
                source="llm",
            )
        except (KeyError, TypeError, ValueError) as e:
            raise LLMOutputError(f"裁决输出不符合 schema: {e}") from e

    # ---------- 图片分析 ----------

    async def analyze_image(self, image_bytes: bytes) -> dict[str, Any]:
        """多模态图片分析；用视觉模型（ASDA_LLM_VISION_MODEL 或主模型）。"""
        b64 = base64.b64encode(image_bytes).decode()
        raw = await self._complete(
            [
                {"role": "system", "content": self._prompts.get("image_analysis")},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "分析这张商品照片是否存在运输破损。"},
                        {"type": "image_url", "image_url": {"url": f"data:{guess_image_mime(image_bytes)};base64,{b64}"}},
                    ],
                },
            ],
            temperature=0,
            model=self._vision_model,
            json_mode=True,
        )
        return self._parse_json(raw)

    # ---------- 翻译 ----------

    async def translate(self, text: str, target_lang: str = "en") -> str:
        """翻译入站消息；调用方按 sha256 缓存（IMPLEMENTATION.md §8.4）。"""
        if not text or text.strip() == "":
            return text
        raw = await self._complete(
            [
                {"role": "system", "content": self._prompts.render("translate", target_lang=target_lang)},
                {"role": "user", "content": self._safe_text(text)},
            ],
            temperature=0.2,
        )
        return raw.strip()

    # ---------- 意图信号抽取（正则兜底） ----------

    async def analyze_signals(self, text: str) -> dict[str, Any]:
        """正则未命中时的语义信号抽取（JSON 强约束）。"""
        raw = await self._chat(self._prompts.get("signals"), self._safe_text(text))
        return self._parse_json(raw)

    # ---------- 政策检索 query 提炼 ----------

    async def extract_policy_query(self, buyer_message_en: str, category: str | None = None) -> dict[str, Any]:
        """从买家消息提炼 RAG 检索词（不直接用原文检索，召回更准）。"""
        user = {"买家消息": self._safe_text(buyer_message_en), "订单类目": category or "未知"}
        raw = await self._chat(self._prompts.get("policy_query"), json.dumps(user, ensure_ascii=False))
        return self._parse_json(raw)

    # ---------- 未知物流事件归一化兜底 ----------

    async def normalize_tracking_events(self, raw_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """规则层覆盖不了的物流事件 → LLM 归一化（JSON 强约束）。"""
        raw = await self._chat(self._prompts.get("tracking_normalize"), json.dumps(raw_events, ensure_ascii=False))
        data = self._parse_json(raw)
        return data if isinstance(data, list) else data.get("results", [])

    # ---------- 邮件回复生成 ----------

    async def draft_email_reply(self, buyer_message_en: str, context: str = "") -> str:
        """订单无法定位时的邮件自动回复（文本输出）。"""
        return (await self._chat(self._prompts.get("email_reply"), f"买家邮件：\n{self._safe_text(buyer_message_en)}\n\n背景：{context}")).strip()

    # ---------- 实体抽取兜底 ----------

    async def extract_order(self, text: str) -> dict[str, Any]:
        raw = await self._complete(
            [
                {"role": "system", "content": self._prompts.get("extract_order")},
                {"role": "user", "content": text},
            ],
            temperature=0,
            json_mode=True,
        )
        return self._parse_json(raw)

    # ---------- 内部 ----------

    async def _chat(self, system: str, user: str) -> str:
        """文本 JSON 对话（裁决/抽取用）。"""
        return await self._complete(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=0,
            json_mode=True,
        )

    async def _complete(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float,
        model: str | None = None,
        json_mode: bool = False,
    ) -> str:
        """统一补全调用；兼容端不支持 response_format 时自动降级重试一次。"""
        kwargs: dict[str, Any] = {
            "model": model or self._model,
            "temperature": temperature,
            "messages": messages,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        try:
            resp = await self._client.chat.completions.create(**kwargs)
        except Exception as e:
            if json_mode and "response_format" in kwargs:
                kwargs.pop("response_format")
                try:
                    resp = await self._client.chat.completions.create(**kwargs)
                except Exception:
                    raise LLMError(f"LLM 调用失败（含降级重试）: {e}") from e
            else:
                raise LLMError(f"LLM 调用失败: {e}") from e
        return resp.choices[0].message.content or ""

    @staticmethod
    def _parse_json(raw: str) -> dict[str, Any]:
        """解析 JSON，容忍 markdown 代码块围栏与 GLM box 标记（<|begin_of_box|>...<|end_of_box|>）。"""
        cleaned = _MARKDOWN_FENCE.sub("", raw).strip()
        # GLM 系列（如 GLM-4.5V）用 <|begin_of_box|>/<|end_of_box|> 包裹 JSON
        if "<|begin_of_box|>" in cleaned:
            cleaned = cleaned.split("<|begin_of_box|>", 1)[1].split("<|end_of_box|>", 1)[0].strip()
        try:
            data = json.loads(cleaned)
            if not isinstance(data, dict):
                raise ValueError("not an object")
            return data
        except (json.JSONDecodeError, ValueError) as e:
            raise LLMOutputError(f"LLM 输出非合法 JSON: {e}") from e


def sha256_cache_key(*parts: str) -> str:
    """内容缓存键（翻译/图片分析按内容去重，IMPLEMENTATION.md §8.4）。"""
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def build_llm_client(settings: Settings) -> Any:
    """按 ASDA_LLM_PROVIDER 选择客户端实现：

    - langchain（默认）：LangChain 统一客户端（LangChainLLMClient），结构化输出绑定 + 原生 Anthropic/Gemini
    - openai：OpenAI 兼容直连（LLMClient），轻量（兼容端不支持 function calling 时可选）
    """
    if settings.llm_provider == "langchain":
        from asda_llm.langchain_client import LangChainLLMClient

        return LangChainLLMClient(settings)
    return LLMClient(settings)

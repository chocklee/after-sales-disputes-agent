"""LangGraph 流水线：normalize → collect_evidence → adjudicate → risk_score → execute/escalate。

节点职责（IMPLEMENTATION.md §5 状态机 + §6 模块设计）：
- normalize:          事件 → Case（状态机入口）
- collect_evidence:   订单快照/物流轨迹/翻译/图片 → EvidenceBundle（订单查无 → 直接转人工）
- adjudicate:         规则引擎先判（R1-R6），未命中 → LLM 裁决器（无政策引用 → 人工）
- risk_score:         证据评分 + 硬闸门 G1-G5 + 加权评分 → 三档分流
- execute_actions:    green 档执行（退款/补发/通知），失败 → 转人工
- escalate_to_human:  交接包组装 + AWAITING_HUMAN/ESCALATED

依赖注入：EvidencePorts（connector）+ LLMPorts（LLM），生产用真实实现，测试用替身。
"""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, TypedDict
from uuid import uuid4

from asda_core.config import Settings, get_settings
from asda_core.enums import CaseStatus, Channel, EvidenceType, RiskBand
from asda_core.logging import get_logger, kv
from asda_core.metrics import metrics
from asda_core.models import Case, Verdict
from asda_executors import Executor, MemoryActionRepository
from asda_risk import decide_band, hard_gates, risk_score
from asda_rules import RuleInput, TrackingEvent, adjudicate_by_rules, analyze_shipment
from asda_rules.normalize import normalize_tracking
from langgraph.graph import END, StateGraph

from asda_pipeline.evidence import EvidenceBundle, ImageAnalysis, compute_evidence_score, damage_report_delay_days
from asda_pipeline.ports import EvidencePorts, LLMPorts
from asda_pipeline.templates import TemplateStore

logger = get_logger("asda.pipeline")

ORDER_RE = re.compile(r"\d{3}-\d{7}-\d{7}")

# 意图信号：正则快路径（零 LLM 成本），全部未命中时由 LLM 意图分类兜底（_extract_signals）
_REVIEW_THREAT_RE = re.compile(r"1[- ]?star|negative review|report you|bad review", re.IGNORECASE)
_LOST_CLAIM_RE = re.compile(r"not received|never received|nicht erhalten|no recibido|jamais recu", re.IGNORECASE)
_DAMAGE_RE = re.compile(r"broken|damaged|crack|defective|破损|损坏|开裂|坏的", re.IGNORECASE)
_WANT_RETURN_RE = re.compile(r"want to return|would like to return|i'd like to return|请求退货|想退|退货申请", re.IGNORECASE)
_ADDRESS_ERROR_RE = re.compile(r"wrong address|typed my address|incorrect address", re.IGNORECASE)
_REFUSED_RE = re.compile(r"refus(e|ed|ing) (the )?(package|delivery|parcel|shipment)|refused to accept|refused to sign|拒绝签收|拒收", re.IGNORECASE)

# 进程内缓存：同文本的 LLM 信号只调一次（翻译层已有 sha256 缓存，这里按英文文本再缓存一道）
_SIGNAL_CACHE: dict[str, dict[str, Any]] = {}

_DEFAULT_SIGNALS = {"reports_lost": False, "reports_damage": False, "wants_return": False,
                        "address_error": False, "refused": False, "threatens_review": False, "issue_hint": ""}

# 交接包摘要中文化（枚举 → 中文；与前端标签保持一致）
_HANDOFF_CHANNEL_ZH = {"buyer_message": "站内信", "email": "邮件", "return_request": "退货申请", "a2z_claim": "A2Z 索赔"}
_HANDOFF_LIABILITY_ZH = {"buyer": "买家", "seller": "卖家", "carrier": "物流", "undetermined": "无法判定"}
_HANDOFF_ACTION_ZH = {"refund": "退款", "replacement": "补发", "reject": "拒绝", "investigate": "调查", "escalate": "转人工"}

# 常见英文功能词：英文消息命中率高（>35%）；无变音的外语（德语/法语/西语）命中率极低 → 需翻译
_EN_STOPWORDS = frozenset(
    "the a an is are was were be been being am i you he she it we they my your our "
    "this that these those of to in on at for with from by as and or but not no "
    "have has had do does did can could would should will shall may might please "
    "order package item received refund return replacement shipping delivery arrive arrived "
    "sent today yesterday help want need get got thank thanks me us him her them".split()
)


def _needs_translation(text: str) -> bool:
    """是否需要翻译：非 ASCII 字符，或英文功能词占比过低（无变音外语文案也能识别）。"""
    if not text.isascii():
        return True
    words = re.findall(r"[A-Za-z']+", text)
    if not words:
        return True
    hits = sum(1 for w in words if w.lower() in _EN_STOPWORDS)
    if len(words) < 8:
        return hits == 0  # 短句：只要有英文功能词即视为英文（比例在短句上不稳定）
    return hits / len(words) < 0.30


def _handoff_logistics(bundle: EvidenceBundle) -> dict[str, Any] | None:
    """交接包物流摘要：carrier + 异常 + 最近轨迹事件（原始全量在 TRACKING_EVENTS 证据）。"""
    tracking = bundle.tracking
    if tracking is None:
        return None
    events = tracking.get("events") or []
    return {
        "carrier": tracking.get("carrier"),
        "delivered": bundle.logistics.delivered if bundle.logistics else None,
        "anomalies": [a.type for a in bundle.logistics.anomalies] if bundle.logistics else [],
        "event_count": len(events),
        "recent_events": [
            {"type": e.get("event_type"), "at": e.get("occurred_at"), "location": e.get("location")}
            for e in events[-3:]
        ],
    }


def build_a2z_defense_letter(case: Case) -> str:
    """基于 Case 证据链生成结构化 A-to-Z 申诉辩护函草稿。"""
    order_no = case.order_number or "N/A"
    claim_ref = case.channel_ref
    lines = [
        f"A-to-Z Guarantee Claim Defense — Claim {claim_ref}",
        f"Order Number: {order_no}",
        "",
    ]

    tracking_ev = next((e.payload for e in case.evidence if e.evidence_type == EvidenceType.TRACKING_EVENTS), None)
    logistics_ev = next((e.payload for e in case.evidence if e.evidence_type == EvidenceType.LOGISTICS_EVENT), None)
    if logistics_ev:
        delivered = bool(logistics_ev.get("delivered"))
        proof = logistics_ev.get("delivery_proof") or {}
        lines.append("1. Fulfillment & Delivery Verification:")
        if delivered:
            sig = proof.get("signature") or "on file"
            addr = proof.get("address") or "verified shipping address"
            lines.append(
                f"   - Carrier tracking confirms delivery at {logistics_ev.get('delivered_at') or 'recorded timestamp'} "
                f"(signature: {sig}, address: {addr})."
            )
        else:
            anomalies = ", ".join(a.get("type", "") for a in (logistics_ev.get("anomalies") or [])) or "none"
            lines.append(f"   - Delivery status: not yet delivered; detected anomalies: {anomalies}.")
    if tracking_ev:
        carrier = tracking_ev.get("carrier") or "Carrier"
        tracking_no = tracking_ev.get("tracking_number") or "N/A"
        lines.append(f"   - Carrier: {carrier}, Tracking #: {tracking_no}.")

    if case.verdict:
        lines.extend([
            "",
            "2. Adjudication Summary:",
            f"   - Liability Assessment: {case.verdict.liability.value} ({case.verdict.reason_en or case.verdict.reason_zh})",
        ])
        if case.verdict.policy_citations:
            cits = ", ".join(c.policy_id for c in case.verdict.policy_citations)
            lines.append(f"   - Referenced Policies: {cits}")

    lines.extend([
        "",
        "3. Request:",
        "   - Based on the documented evidence above, please deny/close the claim without defect impact to seller metrics.",
    ])
    return "\n".join(lines)


class PipelineState(TypedDict, total=False):
    event: dict[str, Any]
    case: Case
    bundle: EvidenceBundle
    verdict: Verdict
    band: RiskBand
    gates: list[str]
    handoff: dict[str, Any]
    rollout_mode: str
    rollout_reason: str
    can_auto_execute: bool
    error: str  # 异常/升级原因（订单查无、执行失败等）
    skip: bool  # 终态 case 收到重复事件 → 短路不重复处理


class Pipeline:
    """裁决流水线。构建一次可多次 run（每次事件一个 Case）。

    repo 可选：传入 CaseRepository 时 Case/证据落库（normalize 幂等 create，
    终态节点 update）；None = 纯内存模式（单元测试/演示）。
    """

    def __init__(
        self,
        ports: EvidencePorts,
        llm: LLMPorts,
        settings: Settings | None = None,
        repo: Any = None,  # CaseRepository | None（延迟 import 避免硬依赖）
        executor: Any = None,  # Executor | None；None = 内存动作仓库（测试/演示）
        rag: Any = None,  # PolicyRetriever | None；None = LLM 裁决不附带政策条款
        review_stats_provider: Callable[[], Awaitable[tuple[int, int]]] | None = None,
    ) -> None:
        self.ports = ports
        self.llm = llm
        self.settings = settings or get_settings()
        self.repo = repo
        self.rag = rag
        self._review_stats_provider = review_stats_provider
        self._templates = TemplateStore(self.settings.templates_dir)
        # 统一执行器：幂等键 + actions 落库 + 重试（无 repo 时用内存动作仓库）
        self.executor = executor or Executor(ports=ports, action_repo=MemoryActionRepository(), templates=self._templates)
        self.graph = self._build()

    # ---------- LLM 工具调用轨迹（判定依据审计：页面 + 日志） ----------

    def _trace_llm(self, case: Case, tool: str, summary: dict[str, Any], ms: float, ok: bool = True,
                   input: Any = None, output: Any = None) -> None:
        """记录一次 LLM/RAG 工具调用：工具名 + 依据摘要 + 完整输入/输出 + 耗时，落证据链并打日志。

        input/output 是模型实际收到的内容与返回结果（UI 折叠展示、审计可回放）。
        """
        record = {"tool": tool, "ok": ok, "ms": round(ms, 1), **summary}
        if input is not None:
            record["input"] = input
        if output is not None:
            record["output"] = output
        case.add_evidence(EvidenceType.LLM_CALL, record)
        logger.info(f"llm.trace {kv(case_id=case.id, tool=tool, ok=ok, ms=round(ms, 1))}")

    # ---------- 节点 ----------

    async def normalize(self, state: PipelineState) -> dict[str, Any]:
        event = state["event"]
        case = Case(
            case_no=f"{datetime.now(UTC):%Y%m%d}-{uuid4().hex[:8]}",
            store_id=event.get("store_id", "us-main"),
            channel=Channel(event.get("channel", "buyer_message")),
            channel_ref=event.get("channel_ref", uuid4().hex),
            order_number=event.get("order_hint"),
            customer_id=None,
        )
        case.add_evidence(EvidenceType.MESSAGE_TEXT, {"text": event.get("text", ""), "event_id": event.get("event_id")})
        if self.repo is not None:
            # 幂等 create：同 (store, channel, ref) 已存在时返回 DB 中的 case
            persisted = await self.repo.create(case)
            if persisted.id != case.id:  # 幂等命中（已存在）
                if persisted.status in (CaseStatus.CLOSED, CaseStatus.ESCALATED, CaseStatus.AWAITING_HUMAN):
                    logger.info(f"case.deduplicated {kv(case_id=case.id, status=persisted.status.value, ref=case.channel_ref)}")
                    # 终态重复事件：短路，不重复处理（IMPLEMENTATION.md §6.9 去重）
                    return {"case": persisted, "skip": True}
                case = persisted  # 处理中：并入已有 case 继续
        logger.info(f"case.created {kv(case_id=case.id, channel=case.channel.value, ref=case.channel_ref, order=case.order_number)}")
        return {"case": case}

    async def collect_evidence(self, state: PipelineState) -> dict[str, Any]:
        case: Case = state["case"]
        event = state["event"]
        case.transition(CaseStatus.EVIDENCE_COLLECTING)

        text = event.get("text") or ""
        # 订单号：事件 hint 优先 → 正则抽取 → LLM 抽取兜底（多平台格式；仍失败 → 邮件自动回复 / 其他转人工）
        match = ORDER_RE.search(text)
        order_number = event.get("order_hint") or (match.group(0) if match else None)
        if not order_number:
            try:
                t0 = time.perf_counter()
                llm_extract = await self.llm.extract_order(text)
                candidates = [o for o in (llm_extract.get("order_numbers") or []) if o]
                if candidates:
                    order_number = candidates[0]
                    self._trace_llm(case, "extract_order",
                                    {"text": text[:200], "candidates": candidates,
                                     "confidence": llm_extract.get("confidence")},
                                    (time.perf_counter() - t0) * 1000, input=text, output=llm_extract)
                else:
                    self._trace_llm(case, "extract_order", {"text": text[:200], "candidates": []},
                                    (time.perf_counter() - t0) * 1000, input=text, output=llm_extract)
            except Exception:
                self._trace_llm(case, "extract_order", {"text": text[:200], "error": "failed"},
                                0, ok=False, input=text)
        case.order_number = order_number
        if not order_number:
            if case.channel == Channel.EMAIL:
                return await self._email_order_not_found(case, event, text, "邮件中未找到订单号")
            return {"error": "order_not_found"}

        order = await self.ports.get_order(order_number)
        if order is None:
            if case.channel == Channel.EMAIL:
                return await self._email_order_not_found(case, event, text, f"订单号 {order_number} 查无")
            return {"error": "order_not_found"}
        # 电商平台：订单快照显式字段优先，否则从站点前缀推断（amazon_us → amazon）
        case.platform = order.get("platform") or (order.get("marketplace") or "").split("_")[0] or None

        # 翻译（真实实现带 sha256 缓存）→ 意图信号（正则快路径，未命中才调 LLM）
        translated = text
        if text and _needs_translation(text):
            try:
                t0 = time.perf_counter()
                translated = await self.llm.translate(text)
                self._trace_llm(case, "translate", {"chars_in": len(text), "chars_out": len(translated)},
                                (time.perf_counter() - t0) * 1000, input=text, output=translated)
            except Exception:
                self._trace_llm(case, "translate", {"chars_in": len(text), "error": "failed"}, 0, ok=False, input=text)
                translated = text  # 翻译失败降级用原文（裁决端可处理）
        signals = await self._extract_signals(translated, case)
        case.add_evidence(EvidenceType.SIGNAL_ANALYSIS, signals)

        tracking = await self.ports.get_tracking_by_order(order_number)
        logistics = None
        if tracking:
            # 轨迹归一化：规则层（carrier 别名/事件关键词）+ LLM 兜底（规则覆盖不了的 unknown 事件）
            tracking = await normalize_tracking(tracking, unknown_resolver=self._tracking_unknown_resolver(case))
            events = [
                TrackingEvent(event_type=e["event_type"], occurred_at=datetime.fromisoformat(e["occurred_at"]),
                              location=e.get("location"), proof=e.get("proof"))
                for e in tracking.get("events", [])
            ]
            delivered_at = next((e.occurred_at for e in events if e.event_type == "delivered"), None)
            logistics = analyze_shipment(
                events,
                claimed_lost_after_delivery=signals.get("reports_lost", False),
                damage_report_delay_days=damage_report_delay_days([event], delivered_at),
                has_external_tracking=tracking.get("carrier", "").upper() != "AMZN",
                stalled_threshold_days=self.settings.logistics_stalled_days,
                no_pickup_threshold_hours=self.settings.logistics_no_pickup_hours,
                damage_report_grace_days=self.settings.damage_report_grace_days,
            )

        # 图片分析：image 附件 → 下载 → 多模态破损检测（失败降级不阻塞；带 trace 审计）
        image_analyses: list[ImageAnalysis] = []
        for att in event.get("attachments") or []:
            if att.get("type") != "image" or not att.get("uri"):
                continue
            t0 = time.perf_counter()
            try:
                img_bytes = await self.ports.get_attachment(att["uri"])
                if not img_bytes:
                    self._trace_llm(case, "analyze_image", {"uri": att["uri"], "error": "download_failed"}, 0, ok=False)
                    continue
                raw = await self.llm.analyze_image(img_bytes)
                img_payload: dict[str, Any] = {"image_ref": att["uri"]}
                for k in (
                    "has_damage",
                    "damage_type",
                    "damage_severity",
                    "package_damage_visible",
                    "confidence",
                    "summary_en",
                ):
                    if k in raw and raw[k] is not None:
                        img_payload[k] = raw[k]
                analysis = ImageAnalysis.model_validate(img_payload)
                self._trace_llm(case, "analyze_image",
                                {"uri": att["uri"], "has_damage": analysis.has_damage,
                                 "damage_type": analysis.damage_type, "confidence": analysis.confidence},
                                (time.perf_counter() - t0) * 1000, input={"uri": att["uri"], "bytes": len(img_bytes)}, output=raw)
                image_analyses.append(analysis)
            except Exception as e:  # noqa: BLE001 —— 下载/分析失败降级：判定仍可基于买家描述 + has_image
                self._trace_llm(case, "analyze_image", {"uri": att["uri"], "error": "failed", "detail": str(e)[:300]}, 0, ok=False)

        buyer_profile = event.get("buyer")
        if buyer_profile is None and order.get("customer_id") and hasattr(self.ports, "get_buyer_history"):
            try:
                buyer_profile = await self.ports.get_buyer_history(str(order["customer_id"]))
            except Exception:  # noqa: BLE001 —— 画像采集失败不阻塞主流程
                buyer_profile = None

        bundle = EvidenceBundle(
            order=order,
            logistics=logistics,
            tracking=tracking,
            images=image_analyses,
            messages=[{**event, "translated_text": translated}],
            buyer_profile=buyer_profile,
            signals=signals,
        )
        case.add_evidence(EvidenceType.ORDER_SNAPSHOT, order)
        if buyer_profile is not None:
            case.add_evidence(EvidenceType.BUYER_PROFILE, buyer_profile)
        # 原始轨迹全量落证据链（审计/人工复核可回放，与订单快照同理：存输入不只存结论）
        if tracking is not None:
            case.add_evidence(EvidenceType.TRACKING_EVENTS, tracking)
        if logistics is not None:
            case.add_evidence(EvidenceType.LOGISTICS_EVENT, logistics.model_dump())
        for a in image_analyses:
            case.add_evidence(EvidenceType.IMAGE_ANALYSIS, a.model_dump())
        anomalies = [a.type for a in logistics.anomalies] if logistics else []
        logger.info(f"evidence.collected {kv(case_id=case.id, order=order_number, tracking=bool(logistics), anomalies=anomalies, images=len(image_analyses))}")
        return {"bundle": bundle}

    async def _email_order_not_found(self, case: Case, event: dict[str, Any], text: str, reason: str) -> dict[str, Any]:
        """邮件订单无法定位：LLM 分析邮件 → 生成回复 → 自动发送（带 trace），转人工跟踪。

        返回 error 标记让 escalate_to_human 走 ESCALATED（交接包记录已自动回复）。
        """
        # 翻译（非英文邮件）后交 LLM 生成回复
        translated = text
        if text and _needs_translation(text):
            try:
                t0 = time.perf_counter()
                translated = await self.llm.translate(text)
                self._trace_llm(case, "translate", {"chars_in": len(text), "chars_out": len(translated)},
                                (time.perf_counter() - t0) * 1000, input=text, output=translated)
            except Exception:
                self._trace_llm(case, "translate", {"chars_in": len(text), "error": "failed"}, 0, ok=False, input=text)
                translated = text
        try:
            t0 = time.perf_counter()
            reply = await self.llm.draft_email_reply(translated, context=reason)
            self._trace_llm(case, "draft_email_reply",
                            {"text": text[:200], "reason": reason, "reply_chars": len(reply)},
                            (time.perf_counter() - t0) * 1000, input=translated, output=reply)
        except Exception:
            self._trace_llm(case, "draft_email_reply", {"error": "failed"}, 0, ok=False, input=translated)
            return {"error": "order_not_found"}  # 回复生成失败 → 仍转人工（原逻辑）

        to = event.get("from_email") or "customer@example.com"
        if not self.settings.auto_reply_unmatched_email or self.settings.execution_mode in ("shadow", "copilot"):
            case.add_evidence(EvidenceType.MESSAGE_TEXT, {"text": reply, "kind": "draft_email_reply", "to": to})
            logger.info(f"email.auto_reply_suppressed {kv(case_id=case.id, to=to, mode=self.settings.execution_mode)}")
            return {"error": f"email_drafted:{reason}"}

        subject = "Re: Your recent inquiry - we need a little more information"
        sent = await self.ports.send_email(to, subject, reply)
        logger.info(f"email.auto_replied {kv(case_id=case.id, to=to, email_id=sent.get('email_id'), reason=reason)}")
        case.add_evidence(EvidenceType.MESSAGE_TEXT, {"text": reply, "kind": "auto_email_reply", "to": to, "email_id": sent.get("email_id")})
        return {"error": f"email_replied:{reason}"}

    def _tracking_unknown_resolver(self, case: Case):
        """未知物流事件的 LLM 归一化兜底（规则层覆盖不了才调用，带 trace）。"""

        async def resolve(unknown_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
            t0 = time.perf_counter()
            try:
                results = await self.llm.normalize_tracking_events(unknown_events)
                self._trace_llm(case, "tracking_normalize",
                                {"unknown_count": len(unknown_events), "resolved": len(results)},
                                (time.perf_counter() - t0) * 1000,
                                input=unknown_events, output=results)
                return results
            except Exception:
                self._trace_llm(case, "tracking_normalize", {"unknown_count": len(unknown_events), "error": "failed"},
                                0, ok=False, input=unknown_events)
                return []

        return resolve

    async def _extract_signals(self, text: str, case: Case | None = None) -> dict[str, Any]:
        """混合意图信号抽取：正则快路径命中即用；全部未命中 → LLM 语义分类（失败降级正则结果）。

        正则只覆盖少量高置信措辞；LLM 兜底负责正则抓不住的语义表达（口语/拼写错误/多语言）。
        """
        if not text:
            return dict(_DEFAULT_SIGNALS)
        regex_hits = {
            "reports_lost": _LOST_CLAIM_RE.search(text) is not None,
            "reports_damage": _DAMAGE_RE.search(text) is not None,
            "wants_return": _WANT_RETURN_RE.search(text) is not None,
            "address_error": _ADDRESS_ERROR_RE.search(text) is not None,
            "refused": _REFUSED_RE.search(text) is not None,
            "threatens_review": _REVIEW_THREAT_RE.search(text) is not None,
        }
        if any(regex_hits.values()):
            return {**regex_hits, "issue_hint": ""}  # 正则命中：零 LLM 成本

        cache_key = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if cache_key in _SIGNAL_CACHE:
            if case is not None:  # 缓存命中：记录轨迹（cached 标记），不再调 LLM
                cached_signals = _SIGNAL_CACHE[cache_key]
                self._trace_llm(case, "analyze_signals", {"text": text[:200], "cached": True,
                                                          "signals": {k: cached_signals.get(k) for k in ("reports_lost", "reports_damage", "wants_return", "address_error", "refused", "threatens_review")}}, 0,
                               input=text, output=cached_signals)
            return _SIGNAL_CACHE[cache_key]

        signals = {**regex_hits, "issue_hint": ""}  # 默认（LLM 失败时降级为纯正则结果）
        try:
            t0 = time.perf_counter()
            llm_out = await self.llm.analyze_signals(text)
            if case is not None:
                self._trace_llm(case, "analyze_signals",
                                {"text": text[:200], "signals": {k: llm_out.get(k) for k in ("reports_lost", "reports_damage", "wants_return", "address_error", "refused", "threatens_review")}},
                                (time.perf_counter() - t0) * 1000, input=text, output=llm_out)
            signals = {**regex_hits, **llm_out}  # 合并：LLM 缺字段时保留正则/默认值
        except Exception:
            if case:
                self._trace_llm(case, "analyze_signals", {"text": text[:200], "error": "failed"}, 0, ok=False, input=text)
            logger.warning("signals.llm_failed fallback=regex")
        _SIGNAL_CACHE[cache_key] = signals
        return signals

    async def adjudicate(self, state: PipelineState) -> dict[str, Any]:
        case: Case = state["case"]
        bundle: EvidenceBundle = state["bundle"]
        case.transition(CaseStatus.ADJUDICATING)

        text = (bundle.messages[0].get("translated_text") or "") if bundle.messages else ""
        has_image = any(a.get("type") == "image" for a in (state["event"].get("attachments") or []))

        inp = RuleInput(
            bundle.logistics or analyze_shipment([], has_external_tracking=False),
            buyer_reports_lost=bundle.signals.get("reports_lost", False),
            buyer_reports_damage=bundle.signals.get("reports_damage", False),
            buyer_wants_return=bundle.signals.get("wants_return", False),
            buyer_address_error=bundle.signals.get("address_error", False),
            buyer_refused=bundle.signals.get("refused", False),
            damage_photo_evidence=has_image,
            fba_return_reason_code=state["event"].get("return_reason_code"),
        )
        verdict = adjudicate_by_rules(inp)
        # 政策引用原文缓存：LLM 路径填检索 chunks，规则路径按 policy_id 查库（if 块外共用）
        policy_chunks: list[dict[str, str]] = []

        if verdict is None:  # 规则未命中 → LLM 裁决器（无政策引用 → needs_human）
            order = bundle.order or {}
            # RAG 政策检索：按站点/类目检索当前生效条款（无检索器时传空 → 模型无引用即转人工）
            if self.rag is not None:
                items = order.get("items") or []
                category = items[0].get("category") if items else None
                # 先用 LLM 提炼检索 query（问题类型+商品信息），不直接用买家消息原文检索（召回更准）
                t0 = time.perf_counter()
                query_text = text[:300]  # 提炼失败降级：原文截断
                try:
                    refined = await self.llm.extract_policy_query(text, category)
                    query_text = (refined.get("query") or "").strip() or text[:300]
                    if refined.get("category_hint"):
                        category = refined["category_hint"]
                    self._trace_llm(case, "extract_policy_query",
                                    {"text": text[:200], "query": query_text[:200], "category_hint": category},
                                    (time.perf_counter() - t0) * 1000, input=text, output=refined)
                except Exception:
                    self._trace_llm(case, "extract_policy_query", {"error": "failed"}, 0, ok=False, input=text)
                t0 = time.perf_counter()
                try:
                    policy_chunks = await self.rag.retrieve(
                        query_text,
                        marketplace=order.get("marketplace", "amazon_us"),
                        category=category,
                    )
                    self._trace_llm(case, "rag.retrieve",
                                    {"query": query_text[:200], "marketplace": order.get("marketplace", "amazon_us"),
                                     "category": category, "hits": len(policy_chunks),
                                     "policy_ids": [c.get("policy_id") for c in policy_chunks]},
                                    (time.perf_counter() - t0) * 1000,
                                    input={"query": query_text, "marketplace": order.get("marketplace", "amazon_us"), "category": category},
                                    output=policy_chunks)
                except Exception as e:  # noqa: BLE001
                    self._trace_llm(case, "rag.retrieve", {"error": "failed", "detail": str(e)[:200]}, 0, ok=False)
                    policy_chunks = []
            logger.info(f"adjudicate.llm {kv(case_id=case.id, rag_hits=len(policy_chunks), marketplace=order.get('marketplace', 'amazon_us'))}")
            t0 = time.perf_counter()
            adjudicate_input = {
                "marketplace": order.get("marketplace", "amazon_us"),
                "buyer_message_en": text,
                "order_summary": {
                    "amount_total": order.get("amount_total"),
                    "currency": order.get("currency"),
                    "purchased_at": order.get("purchased_at"),
                    "items": order.get("items", []),
                },
                "logistics_summary": {
                    "delivered": bundle.logistics.delivered if bundle.logistics else None,
                    "anomalies": [a.type for a in bundle.logistics.anomalies] if bundle.logistics else [],
                    "time_in_transit_days": bundle.logistics.time_in_transit_days if bundle.logistics else None,
                },
                "image_analyses": [i.model_dump() for i in bundle.images],
                "policy_chunks": policy_chunks,
                "auto_refund_limit": self.settings.auto_refund_limit,
            }
            try:
                llm_result = await self.llm.adjudicate(**adjudicate_input)
                verdict = Verdict.model_validate(llm_result)
            except Exception as e:  # noqa: BLE001 —— 裁决异常绝不崩溃，降级转人工
                self._trace_llm(
                    case,
                    "adjudicate",
                    {"error": "failed", "detail": str(e)[:200]},
                    (time.perf_counter() - t0) * 1000,
                    ok=False,
                    input=adjudicate_input,
                )
                logger.warning(f"adjudicate.failed {kv(case_id=case.id, error=type(e).__name__)}")
                return {"error": f"adjudicate_failed:{type(e).__name__}"}
            self._trace_llm(case, "adjudicate",
                            {"marketplace": order.get("marketplace", "amazon_us"),
                             "policy_chunks": len(policy_chunks),
                             "issue": verdict.issue_type.value, "liability": verdict.liability.value,
                             "action": verdict.suggested_action, "confidence": verdict.confidence,
                             "citations": [c.policy_id for c in verdict.policy_citations]},
                            (time.perf_counter() - t0) * 1000,
                            input=adjudicate_input, output=verdict.model_dump())

        case.verdict = verdict
        case.issue_type = verdict.issue_type
        case.liability = verdict.liability
        # 政策引用补原文：LLM 路径直接用检索 chunks；规则路径按 policy_id 查库（展示/审计用）
        chunks_by_id = {c.get("policy_id"): c.get("content", "") for c in policy_chunks} if policy_chunks else {}
        for cit in verdict.policy_citations:
            content = chunks_by_id.get(cit.policy_id) or ""
            if not content and self.rag is not None:
                content = (await self.rag.get_by_policy_id(cit.policy_id)) or ""
            cit.content = content
            case.add_evidence(EvidenceType.POLICY_CITATION,
                              {"policy_id": cit.policy_id, "relevance": cit.relevance, "content": content})
        citations = [c.policy_id for c in verdict.policy_citations]
        logger.info(
            "verdict " + kv(case_id=case.id, source=verdict.source, issue=verdict.issue_type.value,
                            liability=verdict.liability.value, action=verdict.suggested_action,
                            confidence=verdict.confidence, citations=citations)
        )
        return {"verdict": verdict}

    async def risk_score(self, state: PipelineState) -> dict[str, Any]:
        case: Case = state["case"]
        bundle: EvidenceBundle = state["bundle"]
        verdict: Verdict = state["verdict"]
        order = bundle.order or {}
        amount = float(order.get("amount_total") or 0.0)

        buyer = bundle.buyer_profile or state["event"].get("buyer")
        buyer_profile = SimpleNamespace(**buyer) if buyer else None

        skus = [i.get("sku", "") for i in order.get("items", [])]
        sku_in_manual_review = any(s in self.settings.manual_review_sku_list for s in skus)

        daily_refund_total = 0.0
        if hasattr(self.executor.repo, "sum_daily_refunds"):
            daily_refund_total = await self.executor.repo.sum_daily_refunds()

        gates = hard_gates(
            amount=amount,
            auto_refund_limit=self.settings.auto_refund_limit,
            buyer=buyer_profile,
            evidence_score=compute_evidence_score(bundle),
            verdict_confidence=verdict.confidence,
            has_policy_citation=bool(verdict.policy_citations),
            sku_in_manual_review=sku_in_manual_review,
            max_refund_per_case=self.settings.max_refund_per_case,
            daily_refund_total=daily_refund_total,
            daily_refund_limit=self.settings.daily_refund_limit,
            g2_a2z_count=self.settings.gate_g2_a2z_count,
            g2_refund_rate=self.settings.gate_g2_refund_rate,
            g2_cases_7d=self.settings.gate_g2_cases_7d,
            g3_evidence_min=self.settings.gate_g3_evidence_min,
            g4_confidence_min=self.settings.gate_g4_confidence_min,
        )
        for gate in gates:
            metrics.inc_gate(gate)
        score = risk_score(
            amount=amount,
            buyer=buyer_profile,
            evidence_score=compute_evidence_score(bundle),
            verdict_confidence=verdict.confidence,
            threatens_review=bundle.signals.get("threatens_review", False),
            auto_refund_limit=self.settings.auto_refund_limit,
            weights=self.settings.risk_weights,
            buyer_weights=self.settings.buyer_risk_weights,
        )
        band, gates = decide_band(score, gates, self.settings)
        if verdict.needs_human and band == RiskBand.GREEN:
            band = RiskBand.YELLOW  # LLM 显式要求人工 → 升档

        effective_mode = self.settings.execution_mode
        rollout_reason = ""
        if effective_mode in ("canary", "full"):
            total_reviews, overrides = 0, 0
            if self._review_stats_provider is not None:
                total_reviews, overrides = await self._review_stats_provider()
            elif self.repo is not None and hasattr(self.repo, "get_recent_review_stats"):
                try:
                    total_reviews, overrides = await self.repo.get_recent_review_stats()
                except Exception:  # noqa: BLE001
                    total_reviews, overrides = 0, 0
            if (
                total_reviews >= self.settings.misjudgment_min_samples
                and (overrides / total_reviews) > self.settings.misjudgment_circuit_breaker_rate
            ):
                effective_mode = "copilot"
                rollout_reason = "circuit_breaker_tripped"
                logger.warning(
                    f"rollout.circuit_breaker {kv(case_id=case.id, total=total_reviews, overrides=overrides)}"
                )

        can_auto_execute = False
        if band == RiskBand.GREEN:
            if effective_mode == "full":
                can_auto_execute = True
            elif effective_mode == "canary":
                if amount <= self.settings.canary_max_amount and case.channel.value in self.settings.canary_channels:
                    can_auto_execute = True
                else:
                    rollout_reason = rollout_reason or "canary_filtered"
            elif effective_mode == "copilot":
                rollout_reason = rollout_reason or "copilot_mode"
            elif effective_mode == "shadow":
                rollout_reason = rollout_reason or "shadow_mode"

        case.risk_score = round(score, 3)
        case.risk_band = band
        logger.info(
            f"risk.scored {kv(case_id=case.id, score=round(score, 3), band=band.value, gates=gates, mode=effective_mode, auto=can_auto_execute)}"
        )
        return {
            "band": band,
            "gates": gates,
            "rollout_mode": effective_mode,
            "rollout_reason": rollout_reason,
            "can_auto_execute": can_auto_execute,
        }

    async def execute_actions(self, state: PipelineState) -> dict[str, Any]:
        case: Case = state["case"]
        verdict: Verdict = state["verdict"]
        bundle: EvidenceBundle = state["bundle"]
        case.transition(CaseStatus.AUTO_EXECUTING)

        order = bundle.order or {}
        order_number = str(order.get("order_number", case.order_number or ""))
        items = order.get("items") or []
        sku = items[0].get("sku", "") if items else ""

        params: dict[str, Any] = {"order_number": order_number}
        if verdict.suggested_action in ("refund", "partial_refund"):
            params["amount"] = float(order.get("amount_total") or 0.0)
        elif verdict.suggested_action == "replacement":
            params["sku"] = sku

        # 统一执行器：幂等键 + actions 落库 + 重试（IMPLEMENTATION.md §6.6）
        result = await self.executor.execute(case, verdict.suggested_action, params=params, actor="agent")
        logger.info(
            "action.executed " + kv(case_id=case.id, action=verdict.suggested_action, status=result.status,
                                    attempts=result.attempt_count, error=result.error, action_id=str(result.action_id))
        )
        if result.status == "failed":
            # 无库存/补发失败 → 转人工，建议退款（保留原语义）
            error = "replacement_failed" if verdict.suggested_action == "replacement" else f"action_failed:{verdict.suggested_action}"
            return {"error": error}
        if result.status == "duplicate" and result.record.get("status") != "success":
            return {"error": "action_needs_human"}  # 幂等命中但历史失败：转人工

        case.transition(CaseStatus.CLOSED)
        metrics.inc_case(
            case.risk_band.value if case.risk_band else "unknown",
            state.get("rollout_mode") or self.settings.execution_mode,
            case.status.value,
        )
        if self.repo is not None:
            await self.repo.update(case)
        return {}

    async def escalate_to_human(self, state: PipelineState) -> dict[str, Any]:
        case: Case = state["case"]
        verdict: Verdict | None = state.get("verdict")
        error = state.get("error")
        rollout_mode = state.get("rollout_mode") or self.settings.execution_mode
        rollout_reason = state.get("rollout_reason") or ""

        if case.status in (CaseStatus.OPEN, CaseStatus.EVIDENCE_COLLECTING):
            case.transition(CaseStatus.ESCALATED)
        else:
            case.transition(CaseStatus.AWAITING_HUMAN)

        bundle = state.get("bundle")
        handoff: dict[str, Any] = {
            "summary_zh": f"{_HANDOFF_CHANNEL_ZH.get(case.channel.value, case.channel.value)} #{case.channel_ref}，"
                          f"订单 {case.order_number or '未知'}，"
                          f"判定 {_HANDOFF_LIABILITY_ZH.get(verdict.liability.value, verdict.liability.value) if verdict else '无法判定'}，"
                          f"建议动作 {_HANDOFF_ACTION_ZH.get(verdict.suggested_action, verdict.suggested_action) if verdict else '转人工'}",
            "suggested_liability": verdict.liability.value if verdict else "undetermined",
            "suggested_action": ("refund" if error == "replacement_failed"
                                 else (verdict.suggested_action if verdict else "escalate")),
            # 人工确认执行时需要：建议退款金额 / 补发 SKU（来自订单快照）
            "suggested_amount": float(bundle.order.get("amount_total") or 0.0) if bundle and bundle.order else None,
            "suggested_sku": (bundle.order.get("items") or [{}])[0].get("sku") if bundle and bundle.order else None,
            "confidence": verdict.confidence if verdict else 0.0,
            "risk_flags": state.get("gates", []),
            # 物流摘要：轨迹事件全量在证据链（TRACKING_EVENTS），这里带精简版供快速决策
            "logistics": _handoff_logistics(bundle) if bundle else None,
            "buyer_profile": bundle.buyer_profile if bundle else None,
            "rollout_mode": rollout_mode,
            "rollout_reason": rollout_reason or None,
            "error": error,
        }
        if rollout_mode == "shadow":
            band = state.get("band")
            handoff["shadow_decision"] = {
                "would_execute": band == RiskBand.GREEN,
                "band": band.value if band is not None else None,
                "suggested_action": handoff["suggested_action"],
                "suggested_amount": handoff["suggested_amount"],
            }
        case.handoff = handoff
        metrics.inc_case(
            case.risk_band.value if case.risk_band else "unknown",
            rollout_mode,
            case.status.value,
        )
        if self.repo is not None:
            await self.repo.update(case)
        logger.info(f"case.escalated {kv(case_id=case.id, status=case.status.value, error=error, gates=state.get('gates'), mode=rollout_mode)}")
        return {"handoff": handoff}

    # ---------- 路由 ----------

    @staticmethod
    def route_after_normalize(state: PipelineState) -> str:
        """终态 case 的重复事件直接结束；否则进入证据收集。"""
        return "done" if state.get("skip") else "collect_evidence"

    @staticmethod
    def route_after_evidence(state: PipelineState) -> str:
        return "escalate" if state.get("error") else "adjudicate"

    @staticmethod
    def route_after_adjudicate(state: PipelineState) -> str:
        return "escalate" if state.get("error") else "risk_score"

    @staticmethod
    def route_by_band(state: PipelineState) -> str:
        if state.get("band") == RiskBand.GREEN and state.get("can_auto_execute", True):
            return "execute"
        return "escalate"

    @staticmethod
    def route_after_execute(state: PipelineState) -> str:
        return "escalate" if state.get("error") else "done"

    # ---------- 构建 ----------

    def _build(self):
        g = StateGraph(PipelineState)
        g.add_node("normalize", self.normalize)
        g.add_node("collect_evidence", self.collect_evidence)
        g.add_node("adjudicate", self.adjudicate)
        g.add_node("risk_score", self.risk_score)
        g.add_node("execute_actions", self.execute_actions)
        g.add_node("escalate", self.escalate_to_human)

        g.set_entry_point("normalize")
        g.add_conditional_edges(
            "normalize", self.route_after_normalize,
            {"collect_evidence": "collect_evidence", "done": END},
        )
        g.add_conditional_edges("collect_evidence", self.route_after_evidence, {"adjudicate": "adjudicate", "escalate": "escalate"})
        g.add_conditional_edges("adjudicate", self.route_after_adjudicate, {"risk_score": "risk_score", "escalate": "escalate"})
        g.add_conditional_edges("risk_score", self.route_by_band, {"execute": "execute_actions", "escalate": "escalate"})
        g.add_conditional_edges("execute_actions", self.route_after_execute, {"escalate": "escalate", "done": END})
        g.add_edge("escalate", END)
        return g.compile()

    async def run(self, event: dict[str, Any]) -> PipelineState:
        """便捷入口：一次事件跑完整流水线。"""
        return await self.graph.ainvoke({"event": event})

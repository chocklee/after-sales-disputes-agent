"""流水线端到端测试：fixtures 覆盖矩阵 → 判定 → 分流 → 执行/转人工（测试替身，不触网）。"""

from __future__ import annotations

import asyncio
from typing import Any

from asda_core.config import get_settings
from asda_core.enums import CaseStatus, EvidenceType, RiskBand
from asda_pipeline import Pipeline

from tests.fakes import FakeLLM, FakePorts, make_event

# fixtures 里德语丢件消息的原文（FakeLLM 有对应翻译）
DE_LOST_TEXT = ("Ich habe meine Bestellung 113-4455667-8901234 immer noch nicht erhalten. "
                "Wo ist das Paket? Seit zwei Wochen keine Aktualisierung. Bitte erstatten oder neu senden.")

CRACKED_MSG = ("Hi, I received the phone case yesterday and it arrived broken - there is a crack "
               "on the top corner. See photo attached. Can you send me a replacement?")


def run(event: dict, ports: FakePorts, llm: FakeLLM | None = None):
    pipeline = Pipeline(ports=ports, llm=llm or FakeLLM(), settings=get_settings())
    return asyncio.run(pipeline.run(event))


def test_damaged_photo_green_replacement_closed():
    """场景1：破损+图片+窗口内 → R5 命中 → green → 自动补发 → closed。"""
    ports = FakePorts()
    state = run(
        make_event(text=CRACKED_MSG, order_hint="113-1234567-8901234",
                   attachments=[{"type": "image", "uri": "s3://mock/cracked.jpg", "sha256": "h1"}]),
        ports,
    )
    assert state["case"].status == CaseStatus.CLOSED
    assert state["band"] == RiskBand.GREEN
    assert state["verdict"].liability.value == "seller"
    assert ("replacement", {"order_id": "113-1234567-8901234", "sku": "SKU-A1"}) in ports.calls
    assert ("send_message", {"order_id": "113-1234567-8901234"}) in ports.calls


def test_stalled_lost_green_refund():
    """场景2：物流停滞7天（德语，需翻译）→ R2 → green → 自动退款。"""
    ports = FakePorts()
    state = run(make_event(text=DE_LOST_TEXT, order_hint="113-4455667-8901234"), ports)
    assert state["case"].status == CaseStatus.CLOSED
    assert state["verdict"].issue_type.value == "lost"
    assert state["verdict"].liability.value == "seller"
    assert ("refund", {"order_id": "113-4455667-8901234", "amount": 32.5}) in ports.calls


def test_high_value_red_awaiting_human():
    """场景3：$189+威胁差评+模糊图 → G1 → red → 转人工（交接包）。"""
    ports = FakePorts()
    state = run(
        make_event(
            text=("This keyboard was already broken when it arrived. I want a full refund of $189 "
                  "or I will leave a 1-star review and file an A-to-Z claim."),
            order_hint="113-3344556-7890123",
            attachments=[{"type": "image", "uri": "s3://mock/blurry.jpg", "sha256": "h2"}],
            buyer={"a2z_count_90d": 0, "refund_rate_90d": 0.05},
        ),
        ports,
    )
    assert state["case"].status == CaseStatus.AWAITING_HUMAN
    assert state["band"] == RiskBand.RED
    assert "G1" in state["gates"]
    # 签收 14 天后报破损 → late_damage_report → R5 不命中，走 LLM/人工；G1 金额闸门必红
    assert state["handoff"]["suggested_action"] in ("replacement", "escalate")
    assert ports.calls == []  # 未执行任何自动动作


def test_delivered_but_claimed_lost_yellow():
    """场景4：已签收+签收证明+买家称未收到 → R1 争议 → yellow → 人工。"""
    ports = FakePorts()
    state = run(
        make_event(
            text="Tracking says delivered on June 1 but I never received the package. My neighbor checked, nothing at my door.",
            order_hint="113-5566778-9012345",
        ),
        ports,
    )
    assert state["case"].status == CaseStatus.AWAITING_HUMAN
    assert state["band"] == RiskBand.YELLOW
    assert state["verdict"].liability.value == "buyer"
    assert ports.calls == []
    # 证据链：原始轨迹全量（可回放）+ 物流分析结论都要有
    evidence_types = {e.evidence_type for e in state["case"].evidence}
    assert EvidenceType.TRACKING_EVENTS in evidence_types
    assert EvidenceType.LOGISTICS_EVENT in evidence_types
    tracking_ev = next(e for e in state["case"].evidence if e.evidence_type == EvidenceType.TRACKING_EVENTS)
    assert tracking_ev.payload["carrier"] == "USPS"
    assert len(tracking_ev.payload["events"]) >= 2  # 轨迹事件全量，非摘要
    # 交接包带物流摘要（人工快速决策），轨迹明细在证据链里
    assert state["handoff"]["logistics"]["carrier"] == "USPS"
    assert state["handoff"]["logistics"]["delivered"] is True
    assert "delivered_but_claimed_lost" in state["handoff"]["logistics"]["anomalies"]


def test_no_order_escalated_with_handoff():
    """场景5：无订单号（法语邮件）→ 订单查无 → escalated + 交接包（禁止猜测）。"""
    ports = FakePorts()
    state = run(make_event(text="Bonjour, je n'ai jamais recu mon colis. C'est scandaleux, remboursez-moi !"), ports)
    assert state["case"].status == CaseStatus.ESCALATED
    assert state["error"] == "order_not_found"
    assert state["handoff"] is not None


def test_replacement_no_stock_escalates_to_refund_suggestion():
    """场景6：补发无库存 → 执行失败 → 转人工建议退款。"""
    ports = FakePorts(out_of_stock_skus={"SKU-A1"})
    state = run(
        make_event(text=CRACKED_MSG, order_hint="113-1234567-8901234",
                   attachments=[{"type": "image", "uri": "s3://mock/cracked.jpg", "sha256": "h1"}]),
        ports,
    )
    assert state["case"].status == CaseStatus.AWAITING_HUMAN
    assert state["error"] == "replacement_failed"
    assert "suggest_refund" in state["handoff"].get("risk_flags", []) or state["handoff"].get("suggested_action") == "refund"


def test_wants_return_rejected_by_r4():
    """明确退货意愿（changed my mind + return）→ 意图信号 wants_return → R4 买家责任拒绝。"""
    ports = FakePorts()
    state = run(
        make_event(text="The item is okay but I changed my mind, can I return it? It arrived yesterday.",
                   order_hint="113-1234567-8901234"),
        ports,
    )
    assert state["verdict"].source == "rule"
    assert state["verdict"].liability.value == "buyer"
    assert state["verdict"].suggested_action == "reject"
    signals = next(e for e in state["case"].evidence if e.evidence_type == EvidenceType.SIGNAL_ANALYSIS)
    assert signals.payload.get("wants_return") is True


def test_rule_miss_llm_fallback_escalates():
    """场景7：规则未命中（正常妥投无异常、无信号）→ LLM 兜底（stub 返回 escalate）→ 转人工。"""
    ports = FakePorts()
    state = run(
        make_event(text="I received the item yesterday but it looks smaller than the pictures, what should I do?",
                   order_hint="113-1234567-8901234"),
        ports,
    )
    assert state["verdict"].source == "llm"
    assert state["case"].status == CaseStatus.AWAITING_HUMAN
    assert ports.calls == []


def test_llm_extract_order_fallback_on_regex_miss():
    """订单号正则未命中（平台格式差异）→ LLM 抽取兜底 → 订单定位成功，正常走裁决。"""

    class EBayOrderLLM(FakeLLM):
        async def extract_order(self, text: str) -> dict[str, Any]:
            self.extract_order_calls += 1
            return {"order_numbers": ["113-1234567-8901234"], "confidence": 0.95}

    ports = FakePorts()
    llm = EBayOrderLLM()
    state = run(
        make_event(text="My eBay order 9876543210 arrived broken yesterday, please help."),
        ports,
        llm=llm,
    )
    assert llm.extract_order_calls == 1  # 正则未命中 → LLM 兜底被调用
    assert state["case"].order_number == "113-1234567-8901234"
    # 订单定位成功：R5（破损）命中 → 自动补发 close（而非 order_not_found 转人工）
    assert state["case"].status == CaseStatus.CLOSED
    assert state["verdict"].source == "rule"


def test_regex_order_short_circuits_llm_extract():
    """订单号正则命中 → 零 LLM 成本，extract_order 兜底不被调用。"""
    ports = FakePorts()
    llm = FakeLLM()
    run(make_event(text=DE_LOST_TEXT), ports, llm=llm)  # 文本内含 113-4455667-8901234（亚马逊格式）
    assert llm.extract_order_calls == 0


def test_llm_signals_catch_regex_miss():
    """混合信号：正则抓不住的口语表达（my mailbox was empty）→ LLM 意图分类兜底 → R1 仍命中。"""
    ports = FakePorts()
    llm = FakeLLM()
    state = run(
        make_event(text="Tracking says delivered on June 1 but my mailbox was empty - no sign of the package anywhere.",
                   order_hint="113-5566778-9012345"),
        ports,
        llm=llm,
    )
    # 正则（not received/never received...）未命中 → LLM 兜底被调用且信号生效
    assert llm.analyze_signals_calls == 1
    assert state["case"].status == CaseStatus.AWAITING_HUMAN
    assert state["verdict"].liability.value == "buyer"  # 已签收+证明+买家称未收到 → R1
    assert state["band"] == RiskBand.YELLOW


def test_regex_signals_short_circuit_llm():
    """混合信号：正则命中（never received）→ 零 LLM 成本，兜底不被调用。"""
    ports = FakePorts()
    llm = FakeLLM()
    state = run(
        make_event(text="I never received the package, tracking shows delivered though.",
                   order_hint="113-5566778-9012345"),
        ports,
        llm=llm,
    )
    assert llm.analyze_signals_calls == 0
    assert state["verdict"].liability.value == "buyer"


def test_signals_llm_failure_falls_back_to_regex():
    """混合信号：LLM 兜底异常 → 降级为纯正则结果，流水线不崩。"""

    class BrokenSignalsLLM(FakeLLM):
        async def analyze_signals(self, text: str) -> dict:
            raise RuntimeError("llm down")

    ports = FakePorts()
    state = run(
        make_event(text="the parcel never got to me even though it says delivered",
                   order_hint="113-5566778-9012345"),
        ports,
        llm=BrokenSignalsLLM(),
    )
    # LLM 失败 → 信号全 False → R1 不命中 → 规则未命中走 LLM 裁决兜底 → 人工
    assert state["case"].status == CaseStatus.AWAITING_HUMAN
    assert state["verdict"].source == "llm"


def test_llm_trace_recorded_in_evidence():
    """LLM 判定依据：规则未命中时，调用轨迹（工具+依据+耗时）进证据链。"""
    ports = FakePorts()
    state = run(
        make_event(text="I received the item yesterday but it looks smaller than the pictures, what should I do?",
                   order_hint="113-1234567-8901234"),
        ports,
    )
    calls = [e for e in state["case"].evidence if e.evidence_type == EvidenceType.LLM_CALL]
    tools = [e.payload["tool"] for e in calls]
    # 规则未命中 → 必须调用 LLM 裁决；信号正则未命中 → 信号抽取也走了 LLM
    assert "adjudicate" in tools
    assert "analyze_signals" in tools
    adj = next(e.payload for e in calls if e.payload["tool"] == "adjudicate")
    assert adj["ok"] is True
    assert adj["ms"] >= 0
    assert adj["issue"] == "other" and adj["liability"] == "undetermined"  # 依据=裁决结论
    # 模型完整输入/输出已记录（UI 折叠展示）
    assert adj["input"]["buyer_message_en"].startswith("I received the item")
    assert adj["output"]["issue_type"] == "other" and adj["output"]["source"] == "llm"
    sig = next(e.payload for e in calls if e.payload["tool"] == "analyze_signals")
    assert sig["input"].startswith("I received the item")  # 输入=消息全文
    assert isinstance(sig["output"], dict) and "reports_lost" in sig["output"]


def test_llm_trace_absent_when_rules_hit():
    """规则命中（R5 破损）→ 不调 LLM 裁决，证据链无 adjudicate 调用记录。"""
    ports = FakePorts()
    state = run(
        make_event(text=CRACKED_MSG, order_hint="113-1234567-8901234",
                   attachments=[{"type": "image", "uri": "s3://mock/cracked.jpg", "sha256": "h1"}]),
        ports,
    )
    calls = [e for e in state["case"].evidence if e.evidence_type == EvidenceType.LLM_CALL]
    assert all(e.payload["tool"] != "adjudicate" for e in calls)
    assert state["verdict"].source == "rule"


def test_fba_return_request_damaged_rules_hit():
    """FBA 退货申请：DAMAGED 原因码 → R5 政策路径 → 卖家责任退款（需人工确认）。"""
    ports = FakePorts()
    state = run(
        make_event(channel="return_request", channel_ref="ret_1",
                   text="FBA return request: reason code DAMAGED",
                   order_hint="113-2233445-6789012", return_reason_code="DAMAGED"),
        ports,
    )
    assert state["case"].channel.value == "return_request"
    assert state["verdict"].source == "rule"
    assert state["verdict"].liability.value == "seller"
    assert state["verdict"].suggested_action == "refund"
    assert state["case"].status == CaseStatus.AWAITING_HUMAN  # needs_human：政策路径人工确认


def test_a2z_claim_channel_flows():
    """A-to-Z 索赔事件：channel=a2z_claim 归一化后走完整流水线。"""
    ports = FakePorts()
    state = run(
        make_event(channel="a2z_claim", channel_ref="A2Z-2025-0001",
                   text="A-to-Z claim: ITEM_NOT_RECEIVED (package not received), amount 58.0 USD",
                   order_hint="113-5566778-9012345"),
        ports,
    )
    assert state["case"].channel.value == "a2z_claim"
    assert state["case"].order_number == "113-5566778-9012345"
    # 已签收+证明+买家称未收到（文本含 NOT_RECEIVED → 正则命中 lost 信号）→ R1 争议
    assert state["verdict"].liability.value == "buyer"
    assert state["case"].status == CaseStatus.AWAITING_HUMAN


def test_policy_citation_includes_full_text():
    """政策引用带原文：规则命中（R1）→ 按 policy_id 查库补 content，进证据链。"""

    class FakeRag:
        def __init__(self):
            self.get_calls = []

        async def retrieve(self, *args, **kwargs):
            return []

        async def get_by_policy_id(self, policy_id: str) -> str | None:
            self.get_calls.append(policy_id)
            return {
                "amz-us-a2z-3.2": "If the carrier shows delivered with signature, claims of non-receipt require investigation.",
            }.get(policy_id)

    ports = FakePorts()
    rag = FakeRag()
    pipeline = Pipeline(ports=ports, llm=FakeLLM(), settings=get_settings(), rag=rag)
    state = asyncio.run(pipeline.run(make_event(
        text="Tracking says delivered but I never received the package.",
        order_hint="113-5566778-9012345",
    )))
    # R1 命中 → 引用 amz-us-a2z-3.2，且通过 get_by_policy_id 补了原文
    assert state["verdict"].source == "rule"
    assert state["verdict"].policy_citations[0].policy_id == "amz-us-a2z-3.2"
    assert rag.get_calls == ["amz-us-a2z-3.2"]
    assert state["verdict"].policy_citations[0].content.startswith("If the carrier shows delivered")
    # 证据链 payload 也带原文
    cit = next(e for e in state["case"].evidence if e.evidence_type == EvidenceType.POLICY_CITATION)
    assert cit.payload["content"].startswith("If the carrier shows delivered")


def test_needs_translation_detects_foreign_language():
    """翻译检测：非 ASCII 或英文功能词占比低 → 需翻译；英文消息不误伤。"""
    from asda_pipeline.graph import _needs_translation
    assert _needs_translation("Ich habe meine Bestellung immer noch nicht erhalten. Wo ist das Paket?")
    assert _needs_translation("Bonjour, je n'ai jamais recu mon colis. C'est scandaleux!")
    assert _needs_translation("Hola, no he recibido mi pedido todavía.")
    assert _needs_translation("¿Dónde está mi paquete?")  # 非 ASCII
    assert not _needs_translation("I received the package yesterday, thank you so much!")
    assert not _needs_translation("The item is broken, please send a replacement as soon as possible.")
    assert not _needs_translation("Tracking says delivered on June 1 but I never received it.")


def test_rag_query_refined_by_llm_before_retrieve():
    """政策检索前先 LLM 提炼 query：retrieve 收到的是提炼词而非买家消息原文。"""

    class RefineLLM(FakeLLM):
        async def extract_policy_query(self, buyer_message_en: str, category: str | None = None) -> dict:
            return {"query": "damaged item replacement policy", "category_hint": category}

    class FakeRag:
        def __init__(self):
            self.last_query = None

        async def retrieve(self, query, *, marketplace, category):
            self.last_query = query
            return [{"chunk_id": "c1", "policy_id": "amz-us-return-5.1",
                     "content": "damaged items may be returned", "score": 0.8}]

        async def get_by_policy_id(self, policy_id: str) -> str | None:
            return "damaged items may be returned"

    ports = FakePorts()
    rag = FakeRag()
    pipeline = Pipeline(ports=ports, llm=RefineLLM(), settings=get_settings(), rag=rag)
    state = asyncio.run(pipeline.run(make_event(
        text="The phone case arrived but the color looks different from the listing photos, is this normal?",
        order_hint="113-1234567-8901234",
    )))
    # 规则未命中 → 先提炼再检索：rag 收到的 query 是提炼结果，不是原文
    assert rag.last_query == "damaged item replacement policy"
    # 调用轨迹里有提炼记录（辅助调用）
    tools = [e.payload["tool"] for e in state["case"].evidence if e.evidence_type == EvidenceType.LLM_CALL]
    assert "extract_policy_query" in tools
    assert "rag.retrieve" in tools
    refined = next(e.payload for e in state["case"].evidence
                   if e.evidence_type == EvidenceType.LLM_CALL and e.payload["tool"] == "extract_policy_query")
    assert refined["query"] == "damaged item replacement policy"


def test_raw_carrier_tracking_normalized_through_pipeline():
    """真实物流商原始格式轨迹：规则层归一化 + LLM 兜底（Notice Left）→ 分析正常。"""
    ports = FakePorts()
    llm = FakeLLM()
    state = run(
        make_event(
            text="Hi, my mug set shows delivered on the tracking page but I never received it. There was a notice left at my door.",
            order_hint="240123456790",
        ),
        ports,
        llm=llm,
    )
    # 归一化链路生效：carrier 别名 + 事件关键词 + LLM 兜底（Notice Left → exception）
    tracking_ev = next(e for e in state["case"].evidence if e.evidence_type == EvidenceType.TRACKING_EVENTS)
    types = [e["event_type"] for e in tracking_ev.payload["events"]]
    assert tracking_ev.payload["carrier"] == "USPS"  # United States Postal Service → USPS
    assert "picked_up" in types and "delivered" in types
    tools = [e.payload["tool"] for e in state["case"].evidence if e.evidence_type == EvidenceType.LLM_CALL]
    assert "tracking_normalize" in tools  # Notice Left 走了 LLM 兜底
    # 已签收+买家称未收到 → R1 争议
    assert state["verdict"].liability.value == "buyer"
    assert state["case"].status == CaseStatus.AWAITING_HUMAN


def test_reports_damage_without_photo_hits_r5():
    """买家明确报告破损（无图片）→ reports_damage 信号 → R5 卖家责任补发。"""
    ports = FakePorts()
    state = run(
        make_event(text="The mug is broken when I opened the box, the handle fell off.",
                   order_hint="113-1234567-8901234"),
        ports,
    )
    signals = next(e for e in state["case"].evidence if e.evidence_type == EvidenceType.SIGNAL_ANALYSIS)
    assert signals.payload.get("reports_damage") is True
    assert state["verdict"].source == "rule"
    assert state["verdict"].liability.value == "seller"
    assert state["verdict"].suggested_action == "replacement"


def test_email_no_order_llm_replies_and_sends():
    """邮件无订单号：LLM 生成回复并自动发送 → case 转人工跟踪（error 标记 email_replied）。"""
    ports = FakePorts()
    llm = FakeLLM()
    state = run(
        make_event(channel="email", channel_ref="email_no_order",
                   text="Hello, I haven't received my package and I'm very disappointed.",
                   from_email="buyer@example.com"),
        ports,
        llm=llm,
    )
    # 自动回复已发送（LLM 生成内容）
    sent = [c for c in ports.calls if c[0] == "send_email"]
    assert len(sent) == 1
    assert sent[0][1]["to"] == "buyer@example.com"
    # 转人工跟踪，交接包记录原因
    assert state["case"].status == CaseStatus.ESCALATED
    assert "email_replied" in (state.get("error") or "")
    # LLM 调用轨迹：draft_email_reply
    tools = [e.payload["tool"] for e in state["case"].evidence if e.evidence_type == EvidenceType.LLM_CALL]
    assert "draft_email_reply" in tools


# ---------- R7 退回寄件人（fixture：113-6677889-0123456，UPS returned） ----------

def test_r7_returned_address_error_rejected():
    """退回 + 买家承认地址错误 → R7a 买家责任拒绝（reject 自动发送）。"""
    ports = FakePorts()
    state = run(
        make_event(text="I typed my address wrong, sorry. The package was returned to you.",
                   order_hint="113-6677889-0123456"),
        ports,
    )
    signals = next(e for e in state["case"].evidence if e.evidence_type == EvidenceType.SIGNAL_ANALYSIS)
    assert signals.payload.get("address_error") is True
    assert state["verdict"].source == "rule"
    assert state["verdict"].liability.value == "buyer"
    assert state["verdict"].suggested_action == "reject"
    assert "地址错误" in state["verdict"].reason_zh
    assert state["case"].status == CaseStatus.CLOSED  # reject 自动执行
    assert ("send_message", {"order_id": "113-6677889-0123456"}) in ports.calls


def test_r7_returned_refused_rejected():
    """退回 + 买家拒收 → R7b 买家责任拒绝（refused 信号走正则快路径）。"""
    ports = FakePorts()
    state = run(
        make_event(text="I refused the package at the door, I don't want it anymore.",
                   order_hint="113-6677889-0123456"),
        ports,
    )
    signals = next(e for e in state["case"].evidence if e.evidence_type == EvidenceType.SIGNAL_ANALYSIS)
    assert signals.payload.get("refused") is True
    assert state["verdict"].source == "rule"
    assert state["verdict"].liability.value == "buyer"
    assert state["verdict"].suggested_action == "reject"
    assert "拒收" in state["verdict"].reason_zh


def test_r7_returned_no_buyer_fault_awaiting_human_refund():
    """退回且无买家原因 → R7d 卖家责任退款，人工确认（验货后执行）。"""
    ports = FakePorts()
    state = run(
        make_event(text="Where is my package? It has been a month.",
                   order_hint="113-6677889-0123456"),
        ports,
    )
    assert state["verdict"].source == "rule"
    assert state["verdict"].liability.value == "seller"
    assert state["verdict"].suggested_action == "refund"
    assert state["verdict"].policy_citations[0].policy_id == "amz-us-undeliverable-6.1"
    assert state["case"].status == CaseStatus.AWAITING_HUMAN
    assert ports.calls == []  # 未自动退款（人工确认）


# ---------- 图片分析接入流水线（get_attachment → analyze_image → IMAGE_ANALYSIS 证据） ----------

def test_image_analysis_recorded_in_evidence():
    """破损 + 图片附件 → 下载 → 多模态分析 → bundle.images + IMAGE_ANALYSIS 证据 + trace。"""
    ports = FakePorts()
    state = run(
        make_event(text=CRACKED_MSG, order_hint="113-1234567-8901234",
                   attachments=[{"type": "image", "uri": "s3://mock/cracked_case_01.png", "sha256": "h1"}]),
        ports,
    )
    # 图片分析结果进证据链与 bundle（判定仍走 R5 补发）
    analyses = [e for e in state["case"].evidence if e.evidence_type == EvidenceType.IMAGE_ANALYSIS]
    assert len(analyses) == 1
    assert analyses[0].payload["image_ref"].endswith("cracked_case_01.png")
    assert analyses[0].payload["confidence"] == 0.3  # FakeLLM stub
    assert len(state["bundle"].images) == 1
    # LLM 调用轨迹：analyze_image（辅助调用，与裁决并列可审计）
    tools = [e.payload["tool"] for e in state["case"].evidence if e.evidence_type == EvidenceType.LLM_CALL]
    assert "analyze_image" in tools
    assert state["verdict"].source == "rule"
    assert state["case"].status == CaseStatus.CLOSED


def test_image_download_failed_degrades_gracefully():
    """附件下载失败 → 不阻塞流水线（trace 记 download_failed），判定仍可基于买家描述 + has_image。"""
    ports = FakePorts()
    state = run(
        make_event(text=CRACKED_MSG, order_hint="113-1234567-8901234",
                   attachments=[{"type": "image", "uri": "s3://mock/missing_image.png", "sha256": "h1"}]),
        ports,
    )
    assert len(state["bundle"].images) == 0  # 无图片分析结果
    calls = [e.payload for e in state["case"].evidence if e.evidence_type == EvidenceType.LLM_CALL]
    assert any(c["tool"] == "analyze_image" and c.get("error") == "download_failed" for c in calls)
    # 降级后仍按 R5（买家描述破损）自动补发 close
    assert state["verdict"].source == "rule"
    assert state["verdict"].liability.value == "seller"
    assert state["case"].status == CaseStatus.CLOSED


def test_image_analysis_failure_degrades_gracefully():
    """多模态分析抛异常 → 不阻塞流水线（trace 记 failed），判定与执行正常。"""

    class BrokenVisionLLM(FakeLLM):
        async def analyze_image(self, image_bytes: bytes) -> dict:
            raise RuntimeError("vision model down")

    ports = FakePorts()
    state = run(
        make_event(text=CRACKED_MSG, order_hint="113-1234567-8901234",
                   attachments=[{"type": "image", "uri": "s3://mock/cracked_case_01.png", "sha256": "h1"}]),
        ports,
        llm=BrokenVisionLLM(),
    )
    assert state["bundle"].images == []
    calls = [e.payload for e in state["case"].evidence if e.evidence_type == EvidenceType.LLM_CALL]
    assert any(c["tool"] == "analyze_image" and c.get("error") == "failed" for c in calls)
    assert state["case"].status == CaseStatus.CLOSED  # 降级后流水线不中断

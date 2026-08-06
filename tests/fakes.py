"""测试替身（Test Doubles）：供 tests/ 使用，产品代码不依赖。

说明：这不是产品层的 mock——产品 LLM 是真实 API（LLMClient）。测试替身
只存在于测试目录，用于让流水线测试确定性、零成本、不触网。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from asda_core.models import Verdict

FIXTURES = Path(__file__).resolve().parents[1] / "data" / "fixtures"


def load_fixture(name: str) -> list[dict[str, Any]]:
    with (FIXTURES / name).open(encoding="utf-8") as f:
        return json.load(f)


class FakePorts:
    """内存版渠道端口：数据来自真实 fixtures，动作记录调用历史供断言。"""

    def __init__(self, out_of_stock_skus: set[str] | None = None, fail_refund_times: int = 0) -> None:
        self.orders = {o["order_number"]: o for o in load_fixture("orders.json")}
        self.shipments = {s["order_number"]: s for s in load_fixture("shipments.json")}
        self.out_of_stock_skus = out_of_stock_skus or {"SKU-B2"}
        self._fail_refund_left = fail_refund_times  # 故障注入：前 N 次 refund 抛错（测试重试）
        self.calls: list[tuple[str, Any]] = []  # (方法名, 参数)

    async def get_order(self, order_number: str) -> dict[str, Any] | None:
        return self.orders.get(order_number)

    async def get_tracking_by_order(self, order_number: str) -> dict[str, Any] | None:
        return self.shipments.get(order_number)

    async def get_attachment(self, uri: str) -> bytes | None:
        """附件替身：固定字节（PNG 魔数），uri 含 missing 时返回 None（测降级）。"""
        if "missing" in uri:
            return None
        return b"\x89PNG\r\n\x1a\n" + b"fake-image-bytes"

    async def refund(self, order_id: str, amount: float) -> dict[str, Any]:
        if self._fail_refund_left > 0:
            self._fail_refund_left -= 1
            raise RuntimeError("simulated refund failure")
        self.calls.append(("refund", {"order_id": order_id, "amount": amount}))
        return {"refund_id": f"rf_{order_id}", "status": "success"}

    async def replacement(self, order_id: str, sku: str, quantity: int = 1) -> dict[str, Any]:
        self.calls.append(("replacement", {"order_id": order_id, "sku": sku}))
        if sku in self.out_of_stock_skus:
            raise RuntimeError("Insufficient stock")
        return {"replacement_id": f"rp_{order_id}", "new_tracking_number": "REPL-TEST-001", "status": "created"}

    async def send_message(self, order_id: str, body: str) -> dict[str, Any]:
        self.calls.append(("send_message", {"order_id": order_id}))
        return {"message_id": f"out_{order_id}", "status": "sent"}

    async def send_email(self, to: str, subject: str, body: str) -> dict[str, Any]:
        self.calls.append(("send_email", {"to": to, "subject": subject}))
        return {"email_id": f"em_{to}", "status": "sent"}


class FakeLLM:
    """LLM 替身：translate 固定映射；analyze_image 按文件名；adjudicate 兜底 escalate。"""

    def __init__(self, translate_map: dict[str, str] | None = None) -> None:
        self.last_adjudicate_kwargs: dict[str, Any] | None = None
        self.analyze_signals_calls = 0  # 测试断言：正则命中时应为 0（LLM 兜底不触发）
        self.extract_order_calls = 0  # 订单号正则命中时也应保持 0
        self.translate_map = translate_map or {
            "Ich habe meine Bestellung 113-4455667-8901234 immer noch nicht erhalten. Wo ist das Paket? Seit zwei Wochen keine Aktualisierung. Bitte erstatten oder neu senden.":
            "I still have not received my order 113-4455667-8901234. No update for two weeks. Please refund or reship.",
        }

    async def translate(self, text: str, target_lang: str = "en") -> str:
        return self.translate_map.get(text, text)

    async def analyze_image(self, image_bytes: bytes) -> dict[str, Any]:
        return {"has_damage": False, "damage_type": None, "damage_severity": None,
                "package_damage_visible": False, "confidence": 0.3, "summary_en": "stub"}

    async def draft_email_reply(self, buyer_message_en: str, context: str = "") -> str:
        return "Thank you for contacting us. We could not locate your order from the email. Please reply with your order number so we can assist. (stub)"

    async def normalize_tracking_events(self, raw_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """物流归一化替身：未知事件按关键词粗判（测试验证 LLM 兜底被调用）。"""
        out = []
        for ev in raw_events:
            raw_text = f"{ev.get('event_type', '')} {ev.get('description', '')}".lower()
            if "notice" in raw_text or "pickup" in raw_text:
                etype = "exception"
            else:
                etype = "unknown"
            out.append({"index": ev["index"], "event_type": etype, "reason": "stub"})
        return out

    async def extract_policy_query(self, buyer_message_en: str, category: str | None = None) -> dict[str, Any]:
        """检索词提炼替身：返回原文（不改变输入语义，hash 向量检索可命中）。"""
        return {"query": buyer_message_en, "category_hint": category}

    async def analyze_signals(self, text: str) -> dict[str, Any]:
        """信号替身：宽松关键词规则（比 graph 正则更宽，模拟 LLM 能抓住正则漏掉的语义）。"""
        self.analyze_signals_calls += 1
        low = text.lower()
        return {
            "reports_lost": any(k in low for k in [
                "never got", "didn't arrive", "did not arrive", "not delivered",
                "mailbox", "never arrived", "no sign of",
            ]),
            "reports_damage": any(k in low for k in ["broken", "damaged", "crack", "defective", "stitching"]),
            "wants_return": any(k in low for k in ["want to return", "return it", "refund please", "退货"]),
            "address_error": "address" in low and any(k in low for k in ["wrong", "old", "outdated", "error", "mistake"]),
            "refused": any(k in low for k in ["refused the package", "refused delivery", "refused to accept", "拒绝签收", "拒收"]),
            "threatens_review": any(k in low for k in ["feedback", "everyone should know", "scam", "file a claim"]),
            "issue_hint": "stub",
        }

    async def extract_order(self, text: str) -> dict[str, Any]:
        """订单号抽取替身：正则兜底（亚马逊格式），模拟 LLM 识别多平台订单号。"""
        self.extract_order_calls += 1
        import re
        m = re.search(r"\d{3}-\d{7}-\d{7}", text)
        return {"order_numbers": [m.group(0)] if m else [], "confidence": 0.9 if m else 0.0}

    async def adjudicate(self, **kwargs: Any) -> Verdict:
        """规则未命中时的兜底：证据不足 → 转人工（与产品 LLM 契约一致）。"""
        self.last_adjudicate_kwargs = kwargs  # 供测试断言（如 RAG policy_chunks 传入）
        return Verdict(
            issue_type="other",
            liability="undetermined",
            confidence=0.3,
            policy_citations=[],
            suggested_action="escalate",
            needs_human=True,
            reason_en="Rule engine miss; LLM (stub) escalates.",
            reason_zh="规则未命中，LLM 兜底转人工。",
            source="llm",
        )


def make_event(
    channel: str = "buyer_message",
    channel_ref: str = "msg_test",
    text: str = "",
    order_hint: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
    sent_at: str | None = None,
    buyer: dict[str, Any] | None = None,
    return_reason_code: str | None = None,
    from_email: str | None = None,
) -> dict[str, Any]:
    """构造归一化事件（对齐 MockSpApiConnector.poll_messages 输出形状）。

    默认不带消息时间：延迟报破损检测需要 sent_at/received_at 与轨迹时间可比，
    测试未显式给时间时视为无时间信息（不触发 late_damage_report）。
    """
    event = {
        "store_id": "us-main",
        "channel": channel,
        "channel_ref": channel_ref,
        "text": text,
        "attachments": attachments or [],
        "order_hint": order_hint,
        "buyer": buyer,
    }
    if sent_at:
        event["received_at"] = sent_at
    if return_reason_code:
        event["return_reason_code"] = return_reason_code
    if from_email:
        event["from_email"] = from_email
    return event

"""流水线依赖端口（Ports）：connector/LLM 的抽象，测试注入替身、生产注入真实实现。"""

from __future__ import annotations

from typing import Any, Protocol


class EvidencePorts(Protocol):
    """证据收集与动作执行所需的渠道能力（MockSpApiConnector 已实现）。"""

    async def get_order(self, order_number: str) -> dict[str, Any] | None: ...

    async def get_tracking_by_order(self, order_number: str) -> dict[str, Any] | None: ...

    async def get_attachment(self, uri: str) -> bytes | None:
        """下载附件字节（买家消息里的图片/文档）；查无返回 None（图片分析降级，不阻塞流水线）。"""

    async def refund(self, order_id: str, amount: float) -> dict[str, Any]: ...

    async def replacement(self, order_id: str, sku: str, quantity: int = 1) -> dict[str, Any]: ...

    async def send_message(self, order_id: str, body: str) -> dict[str, Any]: ...

    async def send_email(self, to: str, subject: str, body: str) -> dict[str, Any]:
        """发送邮件（自动回复买家；mock 记录，生产走邮件服务）。"""
        ...


class LLMPorts(Protocol):
    """LLM 能力（LLMClient 已实现；测试注入轻量替身）。"""

    async def translate(self, text: str, target_lang: str = "en") -> str: ...

    async def analyze_signals(self, text: str) -> dict[str, Any]:
        """意图信号抽取：reports_lost/address_error/threatens_review/issue_hint（JSON 强约束）。"""
        ...

    async def extract_policy_query(self, buyer_message_en: str, category: str | None = None) -> dict[str, Any]:
        """政策检索 query 提炼：从买家消息提取检索词（问题类型+商品信息），不直接用原文检索。"""
        ...

    async def analyze_image(self, image_bytes: bytes) -> dict[str, Any]: ...

    async def normalize_tracking_events(self, raw_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """未知物流事件归一化兜底：返回 [{index, event_type, reason}]（规则层覆盖不了的才调用）。"""
        ...

    async def draft_email_reply(self, buyer_message_en: str, context: str = "") -> str:
        """邮件回复生成：订单无法定位时，LLM 分析买家邮件并生成回复正文（英文）。"""
        ...

    async def extract_order(self, text: str) -> dict[str, Any]:
        """订单号抽取兜底：正则未命中时 LLM 从消息中识别订单号（多平台格式），返回 {order_numbers, confidence}。"""
        ...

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
    ) -> Any: ...

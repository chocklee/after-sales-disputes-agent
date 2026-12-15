"""送公网 LLM 前的 PII 敏感信息脱敏（邮箱、手机号、银行卡号、SSN），保留电商订单号与物流单号。"""

from __future__ import annotations

import re

# Amazon / 平台订单号形如 113-1234567-8901234，必须保留供模型理解上下文
_ORDER_NUMBER_RE = re.compile(r"\b\d{3}-\d{7}-\d{7}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)|\d{2,4})[\s.-]?\d{3,4}[\s.-]?\d{4}(?!\d)"
)


def redact_pii(text: str) -> str:
    """脱敏邮箱、银行卡号、SSN、手机号，同时保护平台订单号不被误伤。"""
    if not text:
        return text

    preserved: list[str] = []

    def _stash_order(match: re.Match[str]) -> str:
        idx = len(preserved)
        preserved.append(match.group(0))
        return f"__ORDER_TOKEN_{idx}__"

    masked = _ORDER_NUMBER_RE.sub(_stash_order, text)
    masked = _EMAIL_RE.sub("[EMAIL]", masked)
    masked = _SSN_RE.sub("[SSN]", masked)
    masked = _CARD_RE.sub("[CARD]", masked)
    masked = _PHONE_RE.sub("[PHONE]", masked)

    for idx, order_no in enumerate(preserved):
        masked = masked.replace(f"__ORDER_TOKEN_{idx}__", order_no)
    return masked

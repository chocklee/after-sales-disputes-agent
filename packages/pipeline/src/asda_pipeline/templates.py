"""通知邮件模板存储：pipeline 专用子类（必备模板校验），基类在 asda_core。

目录结构（默认 data/templates/，可用 ASDA_TEMPLATES_DIR 覆盖）：
    refund.md        退款通知（占位符 {order_number}）
    replacement.md   补发通知（{order_number} / {tracking_number}）
    reject.md        拒绝模板
    investigate.md   调查/签收证据回复
"""

from __future__ import annotations

from asda_core.templates import TemplateStore as _BaseTemplateStore

REQUIRED_TEMPLATES = ("refund", "replacement", "reject", "investigate")


class TemplateStore(_BaseTemplateStore):
    def _required(self) -> tuple[str, ...]:
        return REQUIRED_TEMPLATES


__all__ = ["REQUIRED_TEMPLATES", "TemplateStore"]

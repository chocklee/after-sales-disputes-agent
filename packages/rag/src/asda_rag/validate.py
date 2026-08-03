"""政策数据校验：入库前强制检查（errors 阻断 / warnings 提示）。

校验项：
- 必填字段：policy_id / marketplace / doc_type / content / version / effective_from
- policy_id 非空且文件内唯一
- doc_type 合法枚举
- version 为正整数
- 日期合法且 effective_to >= effective_from
- content 非空且长度 >= 50（合理政策文本下限，防误抓/空草稿入库）
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

VALID_DOC_TYPES = ("return_policy", "a2z_policy", "category_rule", "message_policy")
REQUIRED_FIELDS = ("policy_id", "marketplace", "doc_type", "content", "version", "effective_from")
MIN_CONTENT_LEN = 50


@dataclass
class ValidationReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return not self.errors


def validate_policies(policies: list[dict[str, Any]]) -> ValidationReport:
    """校验政策列表（草稿/文件入库前调用）。"""
    report = ValidationReport()
    seen_ids: set[str] = set()

    for i, p in enumerate(policies):
        label = f"条目[{i}] policy_id={p.get('policy_id', '<缺失>')}"

        for f in REQUIRED_FIELDS:
            if not p.get(f):
                report.errors.append(f"{label}: 缺少必填字段 {f}")

        policy_id = p.get("policy_id")
        if policy_id:
            if policy_id in seen_ids:
                report.errors.append(f"{label}: policy_id 重复（文件内必须唯一）")
            seen_ids.add(policy_id)

        doc_type = p.get("doc_type")
        if doc_type and doc_type not in VALID_DOC_TYPES:
            report.errors.append(f"{label}: doc_type 非法（合法值: {', '.join(VALID_DOC_TYPES)}）")

        version = p.get("version")
        if version is not None and (not isinstance(version, int) or version <= 0):
            report.errors.append(f"{label}: version 必须为正整数")

        content = p.get("content")
        if content is not None and len(content) < MIN_CONTENT_LEN:
            report.warnings.append(f"{label}: content 过短（{len(content)} < {MIN_CONTENT_LEN} 字，疑似空草稿/抓取失败）")

        effective_from = p.get("effective_from")
        effective_to = p.get("effective_to")
        try:
            from_d = date.fromisoformat(effective_from) if effective_from else None
            to_d = date.fromisoformat(effective_to) if effective_to else None
            if from_d is not None and to_d is not None and to_d < from_d:
                report.errors.append(f"{label}: effective_to 早于 effective_from")
        except ValueError:
            report.errors.append(f"{label}: 日期格式非法（需 ISO 格式 YYYY-MM-DD）")

        if doc_type == "category_rule" and not p.get("category"):
            report.warnings.append(f"{label}: category_rule 建议携带 category")

    return report


def format_report(report: ValidationReport) -> str:
    lines = []
    if report.errors:
        lines.append(f"❌ 校验失败（{len(report.errors)} 个错误，阻断入库）：")
        lines.extend(f"  - {e}" for e in report.errors)
    if report.warnings:
        lines.append(f"⚠️ 警告（{len(report.warnings)} 条，不阻断）：")
        lines.extend(f"  - {w}" for w in report.warnings)
    if not report.errors and not report.warnings:
        lines.append("✅ 校验通过")
    return "\n".join(lines)

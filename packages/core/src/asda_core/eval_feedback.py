"""线上 Bad Case 回流到离线 Eval 评测集的工具模块（脱敏 + 按 case_id 去重）。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any


def _is_bad_case(record: dict[str, Any]) -> bool:
    if record.get("expected"):
        return True
    if bool(record.get("overridden")):
        return True
    human_action = record.get("human_action") or record.get("final_action")
    agent_action = record.get("agent_action") or record.get("predicted_action")
    if human_action and agent_action and str(human_action) != str(agent_action):
        return True
    return str(record.get("feedback") or "").strip().lower() in {"bad", "wrong", "mismatch", "overridden"}


def build_bad_case_entry(record: dict[str, Any], *, redact: bool = True) -> dict[str, Any]:
    """将线上人工复核推翻或失败样本归一化为 seed_cases.jsonl 标准格式。"""
    raw_text = str(record.get("text") or record.get("buyer_message") or "")
    if redact:
        from asda_llm.pii import redact_pii

        text = redact_pii(raw_text)
    else:
        text = raw_text

    cid = str(record.get("case_id") or record.get("id") or "").strip()
    if not cid:
        digest = hashlib.sha256(f"{record.get('order_hint', '')}:{text}".encode()).hexdigest()[:10]
        cid = f"bad_{digest}"

    if isinstance(record.get("expected"), dict):
        expected = dict(record["expected"])
    else:
        human_action = str(record.get("human_action") or record.get("final_action") or "escalate")
        expected = {
            "issue_type": str(record.get("human_issue_type") or record.get("issue_type") or "other"),
            "liability": str(record.get("human_liability") or record.get("liability") or "undetermined"),
            "action": human_action,
            "needs_human": bool(record.get("needs_human", human_action == "escalate")),
        }

    return {
        "case_id": cid,
        "channel": str(record.get("channel") or "buyer_message"),
        "order_hint": record.get("order_hint") or record.get("order_number"),
        "text": text,
        "attachments": list(record.get("attachments") or []),
        "expected": expected,
        "note": str(record.get("note") or record.get("reason") or "线上人工复核回流 Bad Case"),
        "source": "bad_case_feedback",
    }


def _load_existing_case_ids(path: Path) -> set[str]:
    if not path.exists():
        return set()
    ids: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("case_id"):
            ids.add(str(obj["case_id"]))
    return ids


def export_bad_cases_to_jsonl(
    records: Iterable[dict[str, Any]],
    output_path: Path,
    *,
    redact: bool = True,
) -> dict[str, int]:
    """筛选线上 Bad Case，脱敏与去重后追加写入 JSONL 评测集。"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    seen_ids = _load_existing_case_ids(output_path)

    exported = 0
    skipped_duplicate = 0
    skipped_non_bad = 0
    lines_to_append: list[str] = []

    for rec in records:
        if not isinstance(rec, dict) or not _is_bad_case(rec):
            skipped_non_bad += 1
            continue
        entry = build_bad_case_entry(rec, redact=redact)
        cid = entry["case_id"]
        if cid in seen_ids:
            skipped_duplicate += 1
            continue
        seen_ids.add(cid)
        lines_to_append.append(json.dumps(entry, ensure_ascii=False))
        exported += 1

    if lines_to_append:
        with output_path.open("a", encoding="utf-8") as f:
            for line in lines_to_append:
                f.write(line + "\n")

    return {
        "exported": exported,
        "skipped_duplicate": skipped_duplicate,
        "skipped_non_bad": skipped_non_bad,
    }

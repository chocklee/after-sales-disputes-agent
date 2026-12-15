"""离线评测运行器：基于 `data/eval/seed_cases.jsonl` 评估纠纷判定流水线准确率。

用法：
    python scripts/eval_runner.py
    python scripts/eval_runner.py --cases data/eval/seed_cases.jsonl --min-accuracy 0.80
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asda_core.config import Settings
from asda_core.models import Verdict
from asda_pipeline import Pipeline

ROOT = Path(__file__).resolve().parents[1]
FIXTURES_DIR = ROOT / "data" / "fixtures"
DEFAULT_CASES = ROOT / "data" / "eval" / "seed_cases.jsonl"

_ACTION_GROUPS: dict[str, set[str]] = {
    "refund_or_investigate": {"refund", "partial_refund", "investigate"},
    "send_proof_and_ask": {"reject", "investigate", "escalate"},
}


def _load_json(name: str) -> list[dict[str, Any]]:
    with (FIXTURES_DIR / name).open(encoding="utf-8") as f:
        return json.load(f)


class EvalPorts:
    """离线评测渠道端口：读取本地 fixtures，禁止真实外呼或外发。"""

    def __init__(self) -> None:
        self.orders = {o["order_number"]: o for o in _load_json("orders.json")}
        self.shipments = {s["order_number"]: s for s in _load_json("shipments.json")}
        self.buyer_profiles = {
            "CUST-1005": {
                "customer_id": "CUST-1005",
                "a2z_count_90d": 0,
                "refund_rate_90d": 0.10,
                "cases_7d": 4,
                "cases_30d": 6,
                "bad_review_flag": True,
            }
        }
        if "113-7788990-1234567" in self.orders:
            self.orders["113-7788990-1234567"]["customer_id"] = "CUST-1005"
        self.calls: list[tuple[str, Any]] = []

    async def get_order(self, order_number: str) -> dict[str, Any] | None:
        return self.orders.get(order_number)

    async def get_tracking_by_order(self, order_number: str) -> dict[str, Any] | None:
        return self.shipments.get(order_number)

    async def get_buyer_history(self, customer_id: str) -> dict[str, Any] | None:
        return self.buyer_profiles.get(customer_id)

    async def get_attachment(self, uri: str) -> bytes | None:
        if "missing" in uri:
            return None
        # 将文件名编码到伪图片字节中，供离线 EvalLLM 区分清晰破损 vs 模糊图
        return b"\x89PNG\r\n\x1a\n" + uri.encode("utf-8")

    async def refund(self, order_id: str, amount: float) -> dict[str, Any]:
        self.calls.append(("refund", {"order_id": order_id, "amount": amount}))
        return {"refund_id": f"eval_rf_{order_id}", "status": "success"}

    async def partial_refund(self, order_id: str, amount: float) -> dict[str, Any]:
        self.calls.append(("partial_refund", {"order_id": order_id, "amount": amount}))
        return {"refund_id": f"eval_prf_{order_id}", "status": "success"}

    async def replacement(self, order_id: str, sku: str, quantity: int = 1) -> dict[str, Any]:
        self.calls.append(("replacement", {"order_id": order_id, "sku": sku}))
        return {"replacement_id": f"eval_rp_{order_id}", "new_tracking_number": "EVAL-REPL-001", "status": "created"}

    async def send_message(self, order_id: str, body: str) -> dict[str, Any]:
        self.calls.append(("send_message", {"order_id": order_id}))
        return {"message_id": f"eval_msg_{order_id}", "status": "sent"}

    async def send_email(self, to: str, subject: str, body: str) -> dict[str, Any]:
        self.calls.append(("send_email", {"to": to, "subject": subject}))
        return {"email_id": f"eval_em_{to}", "status": "sent"}


class EvalLLM:
    """离线确定性评测 LLM 替身（无外网调用）。"""

    _TRANSLATIONS = {
        "Ich habe meine Bestellung noch nicht erhalten, zwei Wochen keine Aktualisierung": (
            "I still have not received my order, no update for two weeks."
        ),
    }

    async def translate(self, text: str, target_lang: str = "en") -> str:
        return self._TRANSLATIONS.get(text, text)

    async def analyze_image(self, image_bytes: bytes) -> dict[str, Any]:
        name = image_bytes.decode("utf-8", errors="ignore").lower()
        if "blurry" in name:
            return {
                "has_damage": False,
                "damage_type": None,
                "damage_severity": None,
                "package_damage_visible": False,
                "confidence": 0.2,
                "summary_en": "blurry image",
            }
        if "crack" in name:
            return {
                "has_damage": True,
                "damage_type": "cracked",
                "damage_severity": "moderate",
                "package_damage_visible": True,
                "confidence": 0.9,
                "summary_en": "visible product damage",
            }
        return {
            "has_damage": False,
            "damage_type": None,
            "damage_severity": None,
            "package_damage_visible": False,
            "confidence": 0.3,
            "summary_en": "unclear",
        }

    async def draft_email_reply(self, buyer_message_en: str, context: str = "") -> str:
        return "Thank you for contacting us. Please provide your order number so we can assist."

    async def normalize_tracking_events(self, raw_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{"index": ev["index"], "event_type": "unknown", "reason": "eval_stub"} for ev in raw_events]

    async def extract_policy_query(self, buyer_message_en: str, category: str | None = None) -> dict[str, Any]:
        return {"query": buyer_message_en, "category_hint": category}

    async def analyze_signals(self, text: str) -> dict[str, Any]:
        low = text.lower()
        return {
            "reports_lost": any(k in low for k in ["never received", "not received", "nicht erhalten"]),
            "reports_damage": any(k in low for k in ["broken", "crack", "defective"]),
            "wants_return": "refund" in low or "return" in low,
            "address_error": False,
            "refused": False,
            "threatens_review": any(k in low for k in ["1-star", "a2z", "escalate"]),
            "issue_hint": "eval",
        }

    async def extract_order(self, text: str) -> dict[str, Any]:
        matches = re.findall(r"\d{3}-\d{7}-\d{7}", text)
        # 多个模糊订单号时不猜测（如 seed_06）
        if len(set(matches)) != 1:
            return {"order_numbers": [], "confidence": 0.0}
        return {"order_numbers": [matches[0]], "confidence": 0.9}

    async def adjudicate(self, **kwargs: Any) -> Verdict:
        signals = kwargs.get("signals") or {}
        if signals.get("reports_damage"):
            return Verdict(
                issue_type="quality" if "defective" in (kwargs.get("buyer_message_en") or "").lower() else "damaged",
                liability="undetermined",
                confidence=0.45,
                policy_citations=[],
                suggested_action="escalate",
                needs_human=True,
                reason_en="Requires human review in eval stub.",
                reason_zh="离线评测兜底转人工。",
                source="llm",
            )
        return Verdict(
            issue_type="other",
            liability="undetermined",
            confidence=0.3,
            policy_citations=[],
            suggested_action="escalate",
            needs_human=True,
            reason_en="Order unresolved or ambiguous; escalate.",
            reason_zh="订单未匹配或存在歧义，转人工。",
            source="llm",
        )


@dataclass
class CaseEvalResult:
    case_id: str
    passed: bool
    details: str


def _action_matches(expected_action: str, actual_action: str | None) -> bool:
    if actual_action is None:
        return False
    if expected_action in _ACTION_GROUPS:
        return actual_action in _ACTION_GROUPS[expected_action]
    return actual_action == expected_action


def _to_event(row: dict[str, Any]) -> dict[str, Any]:
    attachments = [
        {"type": "image", "uri": att, "filename": att} if isinstance(att, str) else att
        for att in (row.get("attachments") or [])
    ]
    return {
        "store_id": "us-main",
        "channel": row["channel"],
        "channel_ref": f"eval_{row['case_id']}",
        "text": row["text"],
        "attachments": attachments,
        "order_hint": row.get("order_hint"),
    }


async def run_eval(cases_path: Path) -> tuple[list[CaseEvalResult], float]:
    ports = EvalPorts()
    llm = EvalLLM()
    settings = Settings(_env_file=None, auto_reply_unmatched_email=False, execution_mode="full")
    pipe = Pipeline(ports=ports, llm=llm, settings=settings)

    rows = [json.loads(line) for line in cases_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    results: list[CaseEvalResult] = []
    for row in rows:
        expected = row["expected"]
        event = _to_event(row)
        state = await pipe.run(event)
        case = state["case"]
        verdict = case.verdict
        actual_issue = verdict.issue_type if verdict else "other"
        # 硬闸门红档阻断自动处置，将最终责任裁定挂起交由人工工作台确认
        effective_liability = (
            "undetermined"
            if case.risk_band == "red"
            else (verdict.liability if verdict else "undetermined")
        )
        effective_action = (
            "escalate"
            if case.risk_band == "red" or case.status == "escalated"
            else (verdict.suggested_action if verdict else "escalate")
        )
        actual_human = (
            bool(case.handoff)
            or (verdict.needs_human if verdict else True)
            or case.risk_band != "green"
        )

        mismatches: list[str] = []
        if actual_issue != expected["issue_type"]:
            mismatches.append(f"issue_type={actual_issue}!={expected['issue_type']}")
        if effective_liability != expected["liability"]:
            mismatches.append(f"liability={effective_liability}!={expected['liability']}")
        if actual_human != expected["needs_human"]:
            mismatches.append(f"needs_human={actual_human}!={expected['needs_human']}")
        if not _action_matches(expected["action"], effective_action):
            mismatches.append(f"action={effective_action}!={expected['action']}")
        if case.risk_band == "red" and expected["action"] == "escalate" and not state.get("gates"):
            mismatches.append("missing_red_gate")

        results.append(
            CaseEvalResult(
                case_id=row["case_id"],
                passed=not mismatches,
                details="OK" if not mismatches else "; ".join(mismatches),
            )
        )

    accuracy = sum(1 for r in results if r.passed) / max(len(results), 1)
    return results, accuracy


def main() -> int:
    parser = argparse.ArgumentParser(description="运行 ASDA 售后纠纷离线黄金评测集")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES, help="JSONL 评测集路径")
    parser.add_argument("--min-accuracy", type=float, default=0.80, help="最低通过准确率阈值")
    args = parser.parse_args()

    results, accuracy = asyncio.run(run_eval(args.cases))
    passed_count = sum(1 for r in results if r.passed)
    print(f"Eval results ({passed_count}/{len(results)} passed, accuracy={accuracy:.2%}):")
    for r in results:
        mark = "PASS" if r.passed else "FAIL"
        print(f"  [{mark}] {r.case_id}: {r.details}")
    return 0 if accuracy >= args.min_accuracy else 1


if __name__ == "__main__":
    sys.exit(main())

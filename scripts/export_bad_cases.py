"""导出线上人工复核推翻的 Bad Case 到离线 JSONL 评测集（自动脱敏 PII 并去重）。

用法：
    .venv/bin/python scripts/export_bad_cases.py --input bad_reviews.json --output data/eval/bad_cases.jsonl
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from asda_core.eval_feedback import export_bad_cases_to_jsonl

ROOT = Path(__file__).resolve().parents[1]


def _load_records(path: Path) -> list[dict[str, Any]]:
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return []
    if path.suffix.lower() == ".jsonl" or not raw.startswith("["):
        return [json.loads(line) for line in raw.splitlines() if line.strip()]
    data = json.loads(raw)
    if isinstance(data, dict):
        data = data.get("cases") or data.get("items") or []
    return list(data) if isinstance(data, list) else []


def main() -> int:
    parser = argparse.ArgumentParser(description="Export reviewed bad cases to JSONL eval dataset")
    parser.add_argument("--input", required=True, help="JSON 或 JSONL 复核日志文件路径")
    parser.add_argument("--output", default=str(ROOT / "data" / "eval" / "bad_cases.jsonl"), help="目标评测集 JSONL")
    parser.add_argument("--no-redact", action="store_true", help="关闭文本 PII 自动脱敏（默认开启）")
    args = parser.parse_args()

    records = _load_records(Path(args.input))
    stats = export_bad_cases_to_jsonl(records, Path(args.output), redact=not args.no_redact)
    print(json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

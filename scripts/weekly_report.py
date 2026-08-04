"""每周退货原因报表（需求 5）：聚合上周案件 → Markdown + CSV 输出到 data/reports/。

用法：
    .venv/bin/python scripts/weekly_report.py                 # 本周（周一~周日）
    .venv/bin/python scripts/weekly_report.py --week 2025-07-27   # 指定周（周日日期）
    .venv/bin/python scripts/weekly_report.py --out /tmp/reports  # 自定义输出目录
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import date
from pathlib import Path

from asda_core.config import get_settings
from asda_repo import build_weekly_report, create_engine, create_session_factory, render_csv, render_markdown

REPORT_DIR = Path("data/reports")


async def main() -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="每周退货原因报表")
    parser.add_argument("--week", type=date.fromisoformat, default=None,
                        help="周结束日（周日），如 2025-07-27；缺省 = 本周日")
    parser.add_argument("--out", type=Path, default=REPORT_DIR, help="输出目录（默认 data/reports/）")
    args = parser.parse_args()

    engine = create_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    try:
        report = await build_weekly_report(session_factory, week_end=args.week)
    except Exception as e:  # noqa: BLE001
        print(f"报表生成失败（Postgres 可用？docker compose up -d）：{e}")
        return 1
    finally:
        await engine.dispose()

    out_dir = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / f"weekly-{report.week_start.isoformat()}-{report.week_end.isoformat()}.md"
    csv_path = out_dir / f"weekly-{report.week_start.isoformat()}-{report.week_end.isoformat()}.csv"
    md_path.write_text(render_markdown(report), encoding="utf-8")
    csv_path.write_text(render_csv(report), encoding="utf-8")

    print(f"周报已生成（{report.week_start} ~ {report.week_end}）")
    print(f"  Markdown: {md_path}")
    print(f"  CSV:      {csv_path}")
    print("")
    print(render_markdown(report))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

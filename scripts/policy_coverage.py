"""政策覆盖率统计：实际入库 vs 期望覆盖矩阵（暴露空白站点/类型）。

用法：make policy-coverage
期望矩阵：data/policies/coverage_target.json（{"amazon_us": ["return_policy", "a2z_policy", ...]}）
对比 sources.json 声明的 policy_id 是否都已入库。
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from asda_core.config import Settings
from asda_repo import create_engine
from sqlalchemy import text

SOURCES_FILE = Path("data/policies/sources.json")
COVERAGE_TARGET_FILE = Path("data/policies/coverage_target.json")


async def main() -> int:
    settings = Settings(_env_file=None)
    engine = create_engine(settings.database_url)
    try:
        async with engine.connect() as conn:
            rows = (await conn.execute(text(
                "SELECT marketplace, doc_type, count(*) FROM policy_documents "
                "GROUP BY marketplace, doc_type ORDER BY marketplace, doc_type"
            ))).fetchall()
            in_db = {r[0] for r in (await conn.execute(text("SELECT policy_id FROM policy_documents"))).fetchall()}
    finally:
        await engine.dispose()

    actual: dict[str, dict[str, int]] = {}
    for marketplace, doc_type, n in rows:
        actual.setdefault(marketplace, {})[doc_type] = n

    print(f"{'marketplace':<14}{'doc_type':<20}{'条款数'}")
    print("-" * 42)
    for mp in sorted(actual):
        for dt, n in sorted(actual[mp].items()):
            print(f"{mp:<14}{dt:<20}{n}")
    if not actual:
        print("（库中暂无政策——先 make ingest-policies 入库）")

    # 期望矩阵缺失检查
    if COVERAGE_TARGET_FILE.exists():
        targets = json.loads(COVERAGE_TARGET_FILE.read_text(encoding="utf-8"))
        # 跳过 _ 开头的说明键
        missing = [
            f"{mp} × {dt}"
            for mp, types in targets.items()
            if not mp.startswith("_")
            for dt in types
            if actual.get(mp, {}).get(dt, 0) == 0
        ]
        if missing:
            print(f"\n⚠️ 期望覆盖但缺失（{len(missing)}）：")
            for m in missing:
                print(f"  - {m}")
        else:
            print("\n✅ 期望覆盖矩阵全部满足")

    # sources.json 声明 vs 库
    if SOURCES_FILE.exists():
        data = json.loads(SOURCES_FILE.read_text(encoding="utf-8"))
        sources = data.get("sources", data)
        declared = {s["policy_id"] for s in sources if "policy_id" in s}
        missing_ids = declared - in_db
        if missing_ids:
            print(f"\n⚠️ sources.json 声明但未入库（{len(missing_ids)}）：{', '.join(sorted(missing_ids))}")
        else:
            print("✅ sources.json 声明的政策均已在库")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

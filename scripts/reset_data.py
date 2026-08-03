"""清空业务数据（cases/evidence/actions/audit_logs/human_reviews），保留 schema 与政策库。

用途：重跑 make demo 前清理（demo 幂等去重——同事件已存在终态 case 会短路跳过）。

用法：make reset-cases
"""

from __future__ import annotations

import asyncio
import sys

from asda_core.config import Settings
from asda_repo import create_engine
from sqlalchemy import text

TABLES = ("human_reviews", "actions", "audit_logs", "evidence", "cases")


async def main() -> int:
    settings = Settings(_env_file=None)
    engine = create_engine(settings.database_url)
    try:
        async with engine.begin() as conn:
            for table in TABLES:
                await conn.execute(text(f"DELETE FROM {table}"))
        print(f"✅ 已清空业务数据: {', '.join(TABLES)}（政策库/表结构保留）")
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

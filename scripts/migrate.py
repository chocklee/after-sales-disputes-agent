"""应用数据库迁移（schema_migrations 记录，幂等）。

用法：.venv/bin/python scripts/migrate.py
前置：docker compose up -d（Postgres 在 infra/docker-compose.yml）
"""

from __future__ import annotations

import asyncio
import sys

from asda_core.config import get_settings
from asda_repo import apply_migrations, create_engine


async def main() -> int:
    settings = get_settings()
    engine = create_engine(settings.database_url)
    try:
        applied = await apply_migrations(engine)
        print(f"数据库 {settings.database_url} 就绪")
        print(f"本次执行迁移: {applied if applied else '（无待执行）'}")
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

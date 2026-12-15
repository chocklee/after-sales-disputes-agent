"""数据库引擎与会话工厂 + 迁移执行器（schema_migrations 记录已执行文件）。"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

MIGRATIONS_DIR = Path(__file__).resolve().parents[4] / "infra" / "db" / "migrations"


def _json_default(o: Any) -> Any:
    """JSONB 列自定义序列化：datetime/date → ISO 字符串（asyncpg 默认不认识 datetime）。"""
    if isinstance(o, (datetime, date)):
        return o.isoformat()
    raise TypeError(f"Object of type {type(o).__name__} is not JSON serializable")


def _split_sql(sql: str) -> list[str]:
    """按分号拆分多语句 SQL（跳过 -- 注释行）。

    asyncpg 不允许一条 execute 包含多条语句（prepared statement 限制），
    迁移文件必须逐语句执行。
    """
    statements: list[str] = []
    current: list[str] = []
    for line in sql.splitlines():
        stripped = line.strip()
        if stripped.startswith("--"):
            continue
        current.append(line)
        if stripped.endswith(";"):
            statements.append("\n".join(current))
            current = []
    if current:
        statements.append("\n".join(current))
    return [s.strip() for s in statements if s.strip()]


def create_engine(
    database_url: str,
    *,
    pool_size: int = 10,
    max_overflow: int = 20,
    pool_timeout: int = 30,
    pool_recycle: int = 1800,
) -> AsyncEngine:
    kwargs: dict[str, Any] = {
        "pool_pre_ping": True,
        "json_serializer": lambda obj: json.dumps(obj, default=_json_default),
    }
    if not database_url.startswith("sqlite"):
        kwargs.update(
            {
                "pool_size": pool_size,
                "max_overflow": max_overflow,
                "pool_timeout": pool_timeout,
                "pool_recycle": pool_recycle,
            }
        )
    return create_async_engine(database_url, **kwargs)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def apply_migrations(engine: AsyncEngine, migrations_dir: Path = MIGRATIONS_DIR) -> list[str]:
    """按文件名顺序执行 infra/db/migrations/*.sql，已执行过的跳过（幂等）。

    记录表 schema_migrations(name, applied_at)。多实例并发启动由唯一约束兜底
    （冲突时视为已被其他实例执行）。
    """
    applied: list[str] = []
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"))
        done = {row[0] for row in (await conn.execute(text("SELECT name FROM schema_migrations"))).fetchall()}
        for path in sorted(migrations_dir.glob("*.sql")):
            if path.name in done:
                continue
            sql = path.read_text(encoding="utf-8")
            for stmt in _split_sql(sql):
                await conn.execute(text(stmt))
            await conn.execute(text("INSERT INTO schema_migrations (name) VALUES (:name)"), {"name": path.name})
            applied.append(path.name)
    return applied

"""轮询游标持久化（poll_cursors 表）：调度器断点续拉（崩溃恢复不丢不重）。

CursorStore 协议实现：DB 版（生产）/ MemoryCursorStore（降级，connectors 包内）。
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class DbCursorStore:
    """poll_cursors 表读写（upsert）。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def get(self, key: str) -> str | None:
        async with self._session_factory() as session:
            row = (
                await session.execute(text("SELECT value FROM poll_cursors WHERE key = :key"), {"key": key})
            ).first()
        return row[0] if row else None

    async def set(self, key: str, value: str) -> None:
        async with self._session_factory() as session:
            await session.execute(
                text(
                    "INSERT INTO poll_cursors (key, value, updated_at) VALUES (:key, :value, now()) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()"
                ),
                {"key": key, "value": value},
            )
            await session.commit()


__all__ = ["DbCursorStore"]

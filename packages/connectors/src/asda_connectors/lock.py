"""调度器分布式锁（去单点）：支持内存实现（单进程/单测）与 PostgreSQL Advisory Lock（多副本）。"""

from __future__ import annotations

from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class DistributedLock(Protocol):
    """非阻塞分布式锁协议：try_acquire 成功返回 True，锁被其他实例持有返回 False。"""

    async def try_acquire(self, key: str) -> bool: ...

    async def release(self, key: str) -> None: ...


class MemoryLock:
    """进程内非阻塞锁（单机或单元测试使用）。"""

    def __init__(self) -> None:
        self._held: set[str] = set()

    async def try_acquire(self, key: str) -> bool:
        if key in self._held:
            return False
        self._held.add(key)
        return True

    async def release(self, key: str) -> None:
        self._held.discard(key)


class PostgresAdvisoryLock:
    """基于 PostgreSQL pg_try_advisory_lock 的分布式会话锁（按 key 持有独立连接）。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory
        self._sessions: dict[str, Any] = {}

    async def try_acquire(self, key: str) -> bool:
        if key in self._sessions:
            return False
        session = self._sf()
        try:
            conn = await session.connection()
            if conn.dialect.name != "postgresql":
                self._sessions[key] = session
                return True
            row = (
                await conn.execute(text("SELECT pg_try_advisory_lock(hashtext(:k))"), {"k": key})
            ).scalar()
            if bool(row):
                self._sessions[key] = session
                return True
            await session.close()
            return False
        except Exception:
            await session.close()
            raise

    async def release(self, key: str) -> None:
        session = self._sessions.pop(key, None)
        if session is None:
            return
        try:
            conn = await session.connection()
            if conn.dialect.name == "postgresql":
                await conn.execute(text("SELECT pg_advisory_unlock(hashtext(:k))"), {"k": key})
        finally:
            await session.close()

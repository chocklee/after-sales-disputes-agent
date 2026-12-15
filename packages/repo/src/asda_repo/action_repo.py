"""ActionRepository：动作记录落库（actions 表，幂等键去重）。

dict 接口（与 Executor 的内存仓库形状一致），字段：
id / case_id / action_type / amount / currency / payload / status
(pending|success|failed|reverted) / actor / attempt_count / idempotency_key / error / created_at / completed_at
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from asda_repo.orm import ActionORM


class ActionRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def get_by_key(self, idempotency_key: str) -> dict[str, Any] | None:
        async with self._sf() as session:
            row = (
                await session.execute(select(ActionORM).where(ActionORM.idempotency_key == idempotency_key))
            ).scalar_one_or_none()
            return self._to_dict(row) if row else None

    async def create_pending(
        self,
        *,
        case_id: UUID,
        action_type: str,
        idempotency_key: str,
        actor: str = "agent",
        amount: float | None = None,
        currency: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        row = ActionORM(
            id=uuid4(),
            case_id=case_id,
            action_type=action_type,
            amount=amount,
            currency=currency,
            payload=payload,
            status="pending",
            actor=actor,
            attempt_count=0,
            idempotency_key=idempotency_key,
            created_at=datetime.now(UTC),
        )
        async with self._sf() as session:
            async with session.begin():
                session.add(row)
        return self._to_dict(row)

    async def mark(
        self,
        action_id: UUID,
        *,
        status: str,
        error: str | None = None,
        payload: dict[str, Any] | None = None,
        attempt_count: int | None = None,
    ) -> dict[str, Any]:
        async with self._sf() as session:
            async with session.begin():
                row = (await session.execute(select(ActionORM).where(ActionORM.id == action_id))).scalar_one()
                row.status = status
                if error is not None:
                    row.error = error
                if payload is not None:
                    row.payload = payload
                if attempt_count is not None:
                    row.attempt_count = attempt_count
                if status in ("success", "failed", "reverted"):
                    row.completed_at = datetime.now(UTC)
            return self._to_dict(row)

    async def sum_daily_refunds(self) -> float:
        """统计当日（UTC 0 点起）已受理/成功的退款累计金额，供 G1_DAILY 闸门拦截。"""
        start_of_day = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        async with self._sf() as session:
            total = (
                await session.execute(
                    select(func.coalesce(func.sum(ActionORM.amount), 0.0)).where(
                        ActionORM.action_type.in_(("refund", "partial_refund")),
                        ActionORM.status.in_(("pending", "success")),
                        ActionORM.created_at >= start_of_day,
                    )
                )
            ).scalar_one()
            return float(total or 0.0)

    # ---------- 内部 ----------

    @staticmethod
    def _to_dict(row: ActionORM) -> dict[str, Any]:
        return {
            "id": row.id,
            "case_id": row.case_id,
            "action_type": row.action_type,
            "amount": float(row.amount) if row.amount is not None else None,
            "currency": row.currency,
            "payload": row.payload,
            "status": row.status,
            "actor": row.actor,
            "attempt_count": row.attempt_count,
            "idempotency_key": row.idempotency_key,
            "error": row.error,
            "created_at": row.created_at,
            "completed_at": row.completed_at,
        }

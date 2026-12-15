"""CaseRepository：Case（内存模型）↔ 数据库（cases/evidence 表）映射与操作。

幂等：create 按 (store_id, channel, channel_ref) 去重——重复事件返回已存在 Case。
落库内容：Case 快照 + 证据链（evidence 表逐条落库）。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from asda_core.enums import CaseStatus, Channel, EvidenceType, IssueType, Liability, RiskBand
from asda_core.models import Case, EvidenceItem, Verdict
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from asda_repo.orm import AuditLogORM, CaseORM, EvidenceORM, HumanReviewORM

_CHANNEL_MAP = {c.value: c for c in Channel}


# ---------- 序列化 ----------

def case_to_row(case: Case) -> dict[str, Any]:
    """Case → cases 表行字段。"""
    return {
        "id": case.id,
        "case_no": case.case_no or f"ASDA-{case.id.hex[:12]}",
        "store_id": case.store_id,
        "channel": case.channel.value,
        "channel_ref": case.channel_ref,
        "order_number": case.order_number,
        "platform": case.platform,
        "order_id": case.order_id,
        "customer_id": case.customer_id,
        "issue_type": case.issue_type.value if case.issue_type else None,
        "liability": case.liability.value if case.liability else None,
        "status": case.status.value,
        "risk_score": case.risk_score,
        "risk_band": case.risk_band.value if case.risk_band else None,
        "verdict": case.verdict.model_dump() if case.verdict else None,
        "handoff": case.handoff or None,
        "created_at": case.created_at,
        "updated_at": case.updated_at,
        "closed_at": case.closed_at,
    }


def row_to_case(row: CaseORM, evidence: list[EvidenceORM] | None = None) -> Case:
    """cases 表行 → Case（含证据链还原）。"""
    return Case(
        id=row.id,
        case_no=row.case_no,
        store_id=row.store_id,
        channel=_CHANNEL_MAP.get(row.channel, Channel.BUYER_MESSAGE),
        channel_ref=row.channel_ref,
        order_number=row.order_number,
        platform=row.platform,
        order_id=row.order_id,
        customer_id=row.customer_id,
        issue_type=IssueType(row.issue_type) if row.issue_type else None,
        liability=Liability(row.liability) if row.liability else None,
        status=CaseStatus(row.status) if row.status else CaseStatus.OPEN,
        risk_score=float(row.risk_score) if row.risk_score is not None else None,
        risk_band=RiskBand(row.risk_band) if row.risk_band else None,
        verdict=Verdict.model_validate(row.verdict) if row.verdict else None,
        handoff=row.handoff or {},
        evidence=[
            EvidenceItem(
                id=e.id,
                evidence_type=EvidenceType(e.evidence_type),
                payload=e.payload,
                created_at=e.created_at,
            )
            for e in (evidence or [])
        ],
        created_at=row.created_at,
        updated_at=row.updated_at,
        closed_at=row.closed_at,
    )


# ---------- 仓储 ----------

class CaseRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory
        self._locks: dict[UUID, asyncio.Lock] = {}

    @asynccontextmanager
    async def lock_case(self, case_id: UUID) -> AsyncIterator[None]:
        """串行化同一 case_id 的并发复核/写操作（进程内锁 + PostgreSQL advisory lock）。"""
        local_lock = self._locks.setdefault(case_id, asyncio.Lock())
        async with local_lock:
            async with self._sf() as session:
                conn = await session.connection()
                is_pg = conn.dialect.name == "postgresql"
                lock_key = f"asda_case_review:{case_id}"
                if is_pg:
                    await conn.execute(text("SELECT pg_advisory_lock(hashtext(:k))"), {"k": lock_key})
                try:
                    yield
                finally:
                    if is_pg:
                        await conn.execute(text("SELECT pg_advisory_unlock(hashtext(:k))"), {"k": lock_key})

    async def get_by_key(self, store_id: str, channel: str, channel_ref: str) -> Case | None:
        """幂等去重键查询。"""
        async with self._sf() as session:
            row = (
                await session.execute(
                    select(CaseORM).where(
                        CaseORM.store_id == store_id,
                        CaseORM.channel == channel,
                        CaseORM.channel_ref == channel_ref,
                    )
                )
            ).scalar_one_or_none()
            return await self._load_case(session, row) if row else None

    async def create(self, case: Case) -> Case:
        """幂等创建：键冲突时返回已存在 Case。"""
        existing = await self.get_by_key(case.store_id, case.channel.value, case.channel_ref)
        if existing is not None:
            return existing

        async with self._sf() as session:
            async with session.begin():
                row = CaseORM(**case_to_row(case))
                session.add(row)
                for ev in case.evidence:
                    session.add(
                        EvidenceORM(
                            id=ev.id, case_id=case.id, evidence_type=ev.evidence_type.value,
                            payload=ev.payload, created_at=ev.created_at,
                        )
                    )
            return await self.get(case.id) or case

    async def get(self, case_id: UUID) -> Case | None:
        async with self._sf() as session:
            row = (await session.execute(select(CaseORM).where(CaseORM.id == case_id))).scalar_one_or_none()
            return await self._load_case(session, row) if row else None

    async def update(self, case: Case) -> Case:
        """全量更新 case 行 + 证据链（先删后插，保持与内存一致）。"""
        async with self._sf() as session:
            async with session.begin():
                row = (await session.execute(select(CaseORM).where(CaseORM.id == case.id))).scalar_one()
                for key, value in case_to_row(case).items():
                    setattr(row, key, value)
                await session.execute(delete(EvidenceORM).where(EvidenceORM.case_id == case.id))
                for ev in case.evidence:
                    session.add(
                        EvidenceORM(
                            id=ev.id, case_id=case.id, evidence_type=ev.evidence_type.value,
                            payload=ev.payload, created_at=ev.created_at,
                        )
                    )
            return await self.get(case.id) or case

    async def list(
        self,
        *,
        status: CaseStatus | None = None,
        risk_band: str | None = None,
        channel: str | None = None,
        platform: str | None = None,
        limit: int = 50,
    ) -> list[Case]:
        async with self._sf() as session:
            stmt = select(CaseORM).order_by(CaseORM.created_at.desc()).limit(limit)
            if status:
                stmt = stmt.where(CaseORM.status == status.value)
            if risk_band:
                stmt = stmt.where(CaseORM.risk_band == risk_band)
            if channel:
                stmt = stmt.where(CaseORM.channel == channel)
            if platform:
                stmt = stmt.where(CaseORM.platform == platform)
            rows = (await session.execute(stmt)).scalars().all()
            cases = []
            for row in rows:
                cases.append(await self._load_case(session, row))
            return cases

    # ---------- 内部 ----------

    async def record_review_and_close(
        self,
        case: Case,
        *,
        decision: str,
        modified_payload: dict[str, Any] | None = None,
        reviewer: str = "human",
        note: str | None = None,
    ) -> Case:
        """人工复核落库（单事务）：case 终态 closed + human_reviews + audit_logs。

        decision: confirmed | modified | rejected（IMPLEMENTATION.md §6.7/6.9）
        """
        from datetime import UTC
        from datetime import datetime as dt

        async with self._sf() as session:
            async with session.begin():
                row = (
                    await session.execute(select(CaseORM).where(CaseORM.id == case.id).with_for_update())
                ).scalar_one()
                if row.status not in (CaseStatus.AWAITING_HUMAN.value, CaseStatus.ESCALATED.value):
                    raise ValueError(f"Case 状态 {row.status} 不可复核（仅 awaiting_human/escalated）")
                case.transition(CaseStatus.CLOSED)
                for key, value in case_to_row(case).items():
                    setattr(row, key, value)
                session.add(
                    HumanReviewORM(
                        id=uuid4(),
                        case_id=case.id,
                        suggested=case.verdict.model_dump() if case.verdict else {},
                        decision=decision,
                        modified_payload=modified_payload,
                        reviewer=reviewer,
                        reviewed_at=dt.now(UTC),
                    )
                )
                session.add(
                    AuditLogORM(
                        case_id=case.id,
                        actor=reviewer,
                        action=f"human.reviewed:{decision}",
                        detail={"note": note} if note else None,
                        created_at=dt.now(UTC),
                    )
                )
        return case

    async def save_handoff(self, case_id: UUID, handoff: dict[str, Any]) -> Case | None:
        """持久化更新 case.handoff（供双人复核 pending_approval 暂存）。"""
        async with self._sf() as session:
            async with session.begin():
                row = (
                    await session.execute(select(CaseORM).where(CaseORM.id == case_id).with_for_update())
                ).scalar_one_or_none()
                if row is None:
                    return None
                row.handoff = handoff
                row.updated_at = datetime.now(UTC)
            return await self.get(case_id)

    async def get_recent_review_stats(self, days: int = 7) -> tuple[int, int]:
        """统计近期人工复核总次数与覆盖次数（modified/rejected），供误判熔断检查。"""
        since = datetime.now(UTC) - timedelta(days=days)
        async with self._sf() as session:
            total = (
                await session.execute(
                    select(func.count()).select_from(HumanReviewORM).where(HumanReviewORM.reviewed_at >= since)
                )
            ).scalar_one()
            overrides = (
                await session.execute(
                    select(func.count())
                    .select_from(HumanReviewORM)
                    .where(
                        HumanReviewORM.reviewed_at >= since,
                        HumanReviewORM.decision.in_(("modified", "rejected")),
                    )
                )
            ).scalar_one()
            return int(total or 0), int(overrides or 0)

    @staticmethod
    async def _load_case(session: AsyncSession, row: CaseORM) -> Case:
        evidence = (
            await session.execute(
                select(EvidenceORM).where(EvidenceORM.case_id == row.id).order_by(EvidenceORM.created_at)
            )
        ).scalars().all()
        return row_to_case(row, list(evidence))

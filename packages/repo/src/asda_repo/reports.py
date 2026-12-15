"""每周退货原因报表（需求 5：统计每周退货原因，输出给产品/供应链）。

聚合口径（周 = 周一 00:00 至 周日 23:59:59，按 created_at）：
- 案件量按 issue_type / liability / channel / status 分组 + 占比
- 退款金额：actions 表 action_type=refund 且成功（auto + 人工确认都算）
- 环比上一周（案件总量 + 各原因占比）
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from asda_repo.orm import ActionORM, CaseORM, WeeklyReportSnapshotORM

# 报表展示用中文标签（与交接包/前端保持一致）
ISSUE_ZH = {"lost": "丢件", "damaged": "运输破损", "quality": "质量投诉", "not_as_described": "与描述不符", "wrong_item": "错发", "other": "其他"}
LIABILITY_ZH = {"buyer": "买家", "seller": "卖家", "carrier": "物流", "undetermined": "无法判定"}
CHANNEL_ZH = {"buyer_message": "站内信", "email": "邮件", "return_request": "退货申请", "a2z_claim": "A2Z 索赔"}
STATUS_ZH = {"open": "处理中", "evidence_collecting": "取证中", "adjudicating": "判定中", "auto_executing": "自动执行中",
             "awaiting_human": "待人工", "escalated": "已升级", "closed": "已关闭"}


@dataclass
class GroupRow:
    key: str
    label: str
    count: int
    pct: float  # 占本周案件总量百分比（0~100）


@dataclass
class WeeklyReport:
    week_start: date
    week_end: date
    total: int = 0
    by_issue: list[GroupRow] = field(default_factory=list)
    by_liability: list[GroupRow] = field(default_factory=list)
    by_channel: list[GroupRow] = field(default_factory=list)
    by_status: list[GroupRow] = field(default_factory=list)
    refund_amount: float = 0.0
    refund_currency: str = "USD"
    prev_week_total: int = 0  # 环比：上周案件量
    prev_week_issue: dict[str, int] = field(default_factory=dict)  # 环比：上周各原因计数

    def issue_delta(self, key: str) -> int:
        """某原因环比增减（本周 - 上周）。"""
        current = next((r.count for r in self.by_issue if r.key == key), 0)
        return current - self.prev_week_issue.get(key, 0)

    def to_dict(self) -> dict[str, Any]:
        """序列化为 JSON 友好字典（供 API 与快照落库使用）。"""
        data = asdict(self)
        data["week_start"] = self.week_start.isoformat()
        data["week_end"] = self.week_end.isoformat()
        return data


def _week_bounds(week_end: date | None) -> tuple[datetime, datetime]:
    """周窗口：[周一 00:00, 周日 23:59:59]。week_end 缺省 = 本周日（今天所在周）。"""
    end = week_end or (datetime.now(UTC).date() + timedelta(days=(6 - datetime.now(UTC).weekday())))
    start = end - timedelta(days=6)
    return (
        datetime.combine(start, datetime.min.time(), tzinfo=UTC),
        datetime.combine(end, datetime.max.time(), tzinfo=UTC),
    )


async def _group(session: AsyncSession, column: Any, label_map: dict[str, str],
                 start: datetime, end: datetime) -> list[GroupRow]:
    rows = (
        await session.execute(
            select(column, func.count())
            .select_from(CaseORM)
            .where(column.isnot(None), CaseORM.created_at >= start, CaseORM.created_at <= end)
            .group_by(column)
            .order_by(func.count().desc())
        )
    ).all()
    return [GroupRow(key=k, label=label_map.get(k, k), count=n, pct=0.0) for k, n in rows]


async def build_weekly_report(
    session_factory: async_sessionmaker[AsyncSession],
    week_end: date | None = None,
) -> WeeklyReport:
    """聚合一周案件 → WeeklyReport（不含环比 pct 计算，渲染时算）。"""
    start, end = _week_bounds(week_end)
    prev_start, prev_end = start - timedelta(days=7), end - timedelta(days=7)
    report = WeeklyReport(week_start=start.date(), week_end=end.date())

    async with session_factory() as session:
        total = (
            await session.execute(
                select(func.count())
                .select_from(CaseORM)
                .where(CaseORM.created_at >= start, CaseORM.created_at <= end)
            )
        ).scalar()
        report.total = int(total or 0)

        report.by_issue = await _group(session, CaseORM.issue_type, ISSUE_ZH, start, end)
        report.by_liability = await _group(session, CaseORM.liability, LIABILITY_ZH, start, end)
        report.by_channel = await _group(session, CaseORM.channel, CHANNEL_ZH, start, end)
        report.by_status = await _group(session, CaseORM.status, STATUS_ZH, start, end)

        # 退款金额：actions 表成功退款（自动执行 + 人工确认）
        refund = (
            await session.execute(
                select(func.coalesce(func.sum(ActionORM.amount), 0), func.max(ActionORM.currency))
                .select_from(ActionORM)
                .where(ActionORM.action_type == "refund", ActionORM.status == "success",
                       ActionORM.created_at >= start, ActionORM.created_at <= end)
            )
        ).first()
        if refund is not None:
            report.refund_amount = float(refund[0] or 0.0)
            report.refund_currency = refund[1] or "USD"

        # 环比：上周
        prev_total = (
            await session.execute(
                select(func.count())
                .select_from(CaseORM)
                .where(CaseORM.created_at >= prev_start, CaseORM.created_at <= prev_end)
            )
        ).scalar()
        report.prev_week_total = int(prev_total or 0)
        prev_issue_rows = await _group(session, CaseORM.issue_type, ISSUE_ZH, prev_start, prev_end)
        report.prev_week_issue = {r.key: r.count for r in prev_issue_rows}

    # 占比（总量为 0 时全 0）
    for rows in (report.by_issue, report.by_liability, report.by_channel, report.by_status):
        for r in rows:
            r.pct = round(r.count / report.total * 100, 1) if report.total else 0.0
    return report


def render_markdown(report: WeeklyReport) -> str:
    """渲染 Markdown 周报（可直接发给产品/供应链群）。"""
    lines = [
        f"# 每周退货原因报表（{report.week_start.isoformat()} ~ {report.week_end.isoformat()}）",
        "",
        f"- 案件总量：**{report.total}**（上周 {report.prev_week_total}，"
        f"环比 {report.total - report.prev_week_total:+d}）",
        f"- 退款金额：**{report.refund_amount:,.2f} {report.refund_currency}**",
        "",
        "## 退货原因分布",
        "",
        "| 原因 | 案件数 | 占比 | 环比 |",
        "|---|---:|---:|---:|",
    ]
    for r in report.by_issue:
        delta = report.issue_delta(r.key)
        lines.append(f"| {r.label} | {r.count} | {r.pct}% | {delta:+d} |")
    lines += [
        "",
        "## 责任归属",
        "",
        "| 责任方 | 案件数 | 占比 |",
        "|---|---:|---:|",
    ]
    for r in report.by_liability:
        lines.append(f"| {r.label} | {r.count} | {r.pct}% |")
    lines += [
        "",
        "## 渠道分布",
        "",
        "| 渠道 | 案件数 | 占比 |",
        "|---|---:|---:|",
    ]
    for r in report.by_channel:
        lines.append(f"| {r.label} | {r.count} | {r.pct}% |")
    lines += [
        "",
        "## 处理状态",
        "",
        "| 状态 | 案件数 | 占比 |",
        "|---|---:|---:|",
    ]
    for r in report.by_status:
        lines.append(f"| {r.label} | {r.count} | {r.pct}% |")
    lines.append("")
    return "\n".join(lines)


def render_csv(report: WeeklyReport) -> str:
    """CSV 版（产品/供应链可导入表格工具）。"""
    out = ["week_start,week_end,total_cases,prev_week_total,refund_amount,currency",
           f"{report.week_start.isoformat()},{report.week_end.isoformat()},{report.total},{report.prev_week_total},{report.refund_amount:.2f},{report.refund_currency}",
           "", "issue_type,label,count,pct,delta_vs_prev_week"]
    for r in report.by_issue:
        out.append(f"{r.key},{r.label},{r.count},{r.pct},{report.issue_delta(r.key) or 0}")
    out += ["", "liability,label,count,pct"]
    for r in report.by_liability:
        out.append(f"{r.key},{r.label},{r.count},{r.pct}")
    out += ["", "channel,label,count,pct"]
    for r in report.by_channel:
        out.append(f"{r.key},{r.label},{r.count},{r.pct}")
    return "\n".join(out)


class WeeklyReportRepository:
    """每周报表快照仓储（PostgreSQL 落库与历史查询）。"""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def save(self, store_code: str, report: WeeklyReport) -> dict[str, Any]:
        payload = report.to_dict()
        markdown = render_markdown(report)
        now = datetime.now(UTC)
        async with self._sf() as session:
            async with session.begin():
                stmt = (
                    pg_insert(WeeklyReportSnapshotORM)
                    .values(
                        id=uuid4(),
                        store_code=store_code,
                        week_start=report.week_start,
                        week_end=report.week_end,
                        report=payload,
                        markdown=markdown,
                        created_at=now,
                    )
                    .on_conflict_do_update(
                        constraint="uq_weekly_report_store_week",
                        set_={"week_end": report.week_end, "report": payload, "markdown": markdown, "created_at": now},
                    )
                )
                await session.execute(stmt)
        return {
            "store_code": store_code,
            "week_start": report.week_start.isoformat(),
            "week_end": report.week_end.isoformat(),
            "report": payload,
            "markdown": markdown,
            "created_at": now.isoformat(),
        }

    async def list(self, store_code: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        async with self._sf() as session:
            stmt = (
                select(WeeklyReportSnapshotORM)
                .order_by(WeeklyReportSnapshotORM.week_start.desc())
                .limit(max(1, min(limit, 100)))
            )
            if store_code:
                stmt = stmt.where(WeeklyReportSnapshotORM.store_code == store_code)
            rows = (await session.execute(stmt)).scalars().all()
            return [
                {
                    "id": str(r.id),
                    "store_code": r.store_code,
                    "week_start": r.week_start.isoformat(),
                    "week_end": r.week_end.isoformat(),
                    "report": r.report,
                    "markdown": r.markdown,
                    "created_at": r.created_at.isoformat(),
                }
                for r in rows
            ]


__all__ = [
    "WeeklyReport",
    "WeeklyReportRepository",
    "build_weekly_report",
    "render_csv",
    "render_markdown",
]

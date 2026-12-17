"""本地无 Docker/Postgres 离线运行工作台演示服务（端口 8000，内置 6 条典型跨境纠纷工单）。

用法：
    .venv/bin/python scripts/run_demo_workbench.py
"""

from __future__ import annotations

import asyncio
import hashlib
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import uvicorn
from asda_api.auth import CurrentUser
from asda_api.main import create_app
from asda_core.config import PROJECT_ROOT, Settings
from asda_core.enums import CaseStatus, Channel, EvidenceType, RiskBand
from asda_core.models import Case, PolicyCitation, Verdict
from asda_executors import Executor, MemoryActionRepository
from fastapi import FastAPI, Query, Response


class DemoCaseRepository:
    """内存版 Case 仓库（无需本地 Postgres 即可完整支持列表、筛选、详情、复核与闭环）。"""

    def __init__(self, initial_cases: list[Case]) -> None:
        self._cases: dict[UUID, Case] = {c.id: c for c in initial_cases}
        self._locks: dict[UUID, asyncio.Lock] = {}

    @asynccontextmanager
    async def lock_case(self, case_id: UUID):
        lock = self._locks.setdefault(case_id, asyncio.Lock())
        async with lock:
            yield

    async def list(
        self,
        *,
        status: CaseStatus | None = None,
        risk_band: str | None = None,
        channel: str | None = None,
        platform: str | None = None,
        limit: int = 50,
    ) -> list[Case]:
        items = list(self._cases.values())
        if status is not None:
            items = [c for c in items if c.status == status]
        if risk_band:
            items = [c for c in items if str(c.risk_band or "") == risk_band]
        if channel:
            items = [c for c in items if str(c.channel) == channel]
        if platform:
            items = [c for c in items if str(c.platform or "") == platform]
        items.sort(key=lambda c: c.created_at, reverse=True)
        return items[:limit]

    async def get(self, case_id: UUID) -> Case | None:
        return self._cases.get(case_id)

    async def save_handoff(self, case_id: UUID, handoff: dict[str, Any]) -> Case | None:
        case = self._cases.get(case_id)
        if case is None:
            return None
        case.handoff = handoff
        case.updated_at = datetime.now(UTC)
        return case

    async def record_review_and_close(
        self,
        case: Case,
        *,
        decision: str,
        modified_payload: dict[str, Any] | None = None,
        reviewer: str = "human",
        note: str | None = None,
    ) -> Case:
        target = self._cases[case.id]
        target.handoff = {
            **target.handoff,
            "pending_approval": None,
            "review_decision": decision,
            "reviewer": reviewer,
            "review_note": note,
            "modified_payload": modified_payload,
        }
        target.transition(CaseStatus.CLOSED)
        return target


class DemoPorts:
    """离线演示渠道端口（模拟退款/补发/发信/A2Z 申诉提交）。"""

    async def get_order(self, order_number: str) -> dict[str, Any] | None:
        return None

    async def get_tracking_by_order(self, order_number: str) -> dict[str, Any] | None:
        return None

    async def get_attachment(self, uri: str) -> bytes | None:
        if not uri.startswith("s3://mock-bucket/"):
            return None
        rel = uri.removeprefix("s3://mock-bucket/")
        fixtures_root = (PROJECT_ROOT / "data" / "fixtures").resolve()
        path = (fixtures_root / rel).resolve()
        if not path.is_relative_to(fixtures_root):
            return None
        try:
            return path.read_bytes()
        except OSError:
            return None

    async def refund(self, order_id: str, amount: float, *, idempotency_key: str | None = None) -> dict[str, Any]:
        return {"refund_id": f"demo_rf_{order_id[-4:]}", "amount": amount, "idempotency_key": idempotency_key}

    async def replacement(
        self, order_id: str, sku: str, quantity: int = 1, *, idempotency_key: str | None = None
    ) -> dict[str, Any]:
        return {"replacement_id": f"demo_rp_{order_id[-4:]}", "new_tracking_number": "1Z999AA1019999"}

    async def send_message(self, order_id: str, body: str, *, idempotency_key: str | None = None) -> dict[str, Any]:
        return {"message_id": f"demo_msg_{order_id[-4:]}"}

    async def send_email(self, to: str, subject: str, body: str) -> dict[str, Any]:
        return {"email_id": f"demo_em_{to}"}

    async def submit_a2z_defense(
        self, claim_id: str, content: str, *, idempotency_key: str | None = None
    ) -> dict[str, Any]:
        return {"defense_id": f"demo_a2z_{claim_id[-4:]}", "status": "submitted"}


def _seed_demo_cases() -> list[Case]:
    now = datetime.now(UTC)

    c1 = Case(
        id=uuid4(),
        case_no="CASE-202612-0001",
        store_id="us-main",
        channel=Channel.A2Z_CLAIM,
        channel_ref="A2Z-US-99201",
        order_number="113-3344556-7890123",
        platform="amazon",
        issue_type="damaged",
        liability="seller",
        status=CaseStatus.AWAITING_HUMAN,
        risk_score=0.72,
        risk_band=RiskBand.RED,
        verdict=Verdict(
            issue_type="damaged",
            liability="seller",
            confidence=0.84,
            suggested_action="refund",
            needs_human=True,
            source="llm",
            reason_zh="买家反馈机械键盘收货外壳开裂并要求全额退款 $189，超出自动退款阈值 ($100) 与单笔上限 ($150)，且威胁差评升级，触发 G1 金额硬闸门转人工审慎复核。",
            reason_en="Keyboard arrived with cracked housing ($189). Exceeds auto-refund limit and max case cap; escalated for human review.",
            policy_citations=[
                PolicyCitation(
                    policy_id="amz-us-a2z-high-value-2.1",
                    relevance="高价值订单破损理赔条款",
                    content="单笔实付超过 $100 的电子类商品破损索赔，须人工复核照片清晰度与开箱证据后再决定全额或部分退款。",
                )
            ],
        ),
        handoff={
            "claim_id": "A2Z-US-99201",
            "suggested_action": "refund",
            "suggested_amount": 120.0,
            "risk_flags": ["G1"],
            "summary_zh": "机械键盘大额破损 A2Z 索赔，建议优先核实后协商 $120 部分退款或提交抗辩函。",
        },
        created_at=now - timedelta(minutes=15),
    )
    c1.add_evidence(EvidenceType.MESSAGE_TEXT, {
        "text": "The mechanical keyboard box was crushed and the corner is cracked. Refund $189 immediately or I will leave a 1-star review and escalate this A-to-Z claim!",
        "event_id": "ev_a2z_99201",
    })
    c1.add_evidence(EvidenceType.SIGNAL_ANALYSIS, {
        "reports_lost": False,
        "reports_damage": True,
        "wants_return": True,
        "address_error": False,
        "refused": False,
        "threatens_review": True,
        "issue_hint": "高价外设运输破损 + 威胁差评/A2Z 施压",
    })
    c1.add_evidence(EvidenceType.ORDER_SNAPSHOT, {
        "order_number": "113-3344556-7890123",
        "amount_total": 189.0,
        "currency": "USD",
        "purchased_at": (now - timedelta(days=9)).isoformat(),
        "fulfillment_channel": "FBM",
        "items": [{"sku": "KB-PRO-RGB", "title": "75% 客制化机械键盘 Pro", "category": "electronics", "quantity": 1, "unit_price": 189.0}],
    })
    c1.add_evidence(EvidenceType.IMAGE_ANALYSIS, {
        "has_damage": True,
        "damage_type": "housing_crack",
        "damage_severity": "moderate",
        "confidence": 0.78,
        "image_ref": "keyboard_corner_blur.jpg",
        "summary_en": "Minor crack visible on top-left bezel; lighting slightly blurry.",
    })
    c1.add_evidence(EvidenceType.POLICY_CITATION, {
        "policy_id": "amz-us-a2z-high-value-2.1",
        "relevance": "高价值破损人工复核条款",
        "content": "单笔金额超过 $100 的破损争议禁止自动执行退款；若买家保留使用价值可沟通 30%-60% 部分退款方案。",
    })
    c1.add_evidence(EvidenceType.LLM_CALL, {
        "tool": "rag.retrieve",
        "ok": True,
        "ms": 48,
        "hits": 1,
        "policy_ids": ["amz-us-a2z-high-value-2.1"],
        "output": [{"policy_id": "amz-us-a2z-high-value-2.1", "content": "单笔超过 $100 须人工复核。", "score": 0.89}],
    })
    c1.add_evidence(EvidenceType.LLM_CALL, {
        "tool": "adjudicate",
        "ok": True,
        "ms": 840,
        "issue": "damaged",
        "liability": "seller",
        "action": "refund",
        "confidence": 0.84,
        "citations": ["amz-us-a2z-high-value-2.1"],
        "input": {
            "marketplace": "amazon_us",
            "buyer_message_en": "Keyboard corner is cracked, refund $189.",
            "order_summary": {"amount_total": 189.0, "currency": "USD", "items": [{"sku": "KB-PRO-RGB", "title": "75% Mechanical Keyboard", "quantity": 1, "unit_price": 189.0}]},
            "logistics_summary": {"delivered": True, "time_in_transit_days": 5, "anomalies": []},
            "auto_refund_limit": 100.0,
        },
        "output": {
            "issue_type": "damaged",
            "liability": "seller",
            "suggested_action": "refund",
            "confidence": 0.84,
            "needs_human": True,
            "source": "llm",
            "reason_zh": "高价外设破损超单笔自动上限，需人工审核金额。",
        },
    })

    c2 = Case(
        id=uuid4(),
        case_no="CASE-202612-0002",
        store_id="us-main",
        channel=Channel.BUYER_MESSAGE,
        channel_ref="MSG-US-55667",
        order_number="113-5566778-9012345",
        platform="amazon",
        issue_type="lost",
        liability="buyer",
        status=CaseStatus.AWAITING_HUMAN,
        risk_score=0.45,
        risk_band=RiskBand.YELLOW,
        verdict=Verdict(
            issue_type="lost",
            liability="buyer",
            confidence=0.95,
            suggested_action="investigate",
            needs_human=True,
            source="rule",
            reason_zh="承运商 UPS 已于 2 天前完成带签收照片的妥投确认，但买家仍声称未收到，属于签收争议，建议发送签收证明引导邻居/物业核对。",
            reason_en="Tracking shows delivered with photo proof, but buyer claims item not received. Send proof of delivery.",
            policy_citations=[
                PolicyCitation(
                    policy_id="amz-us-pod-dispute-3.2",
                    relevance="妥投签收争议条款",
                    content="有明确签收签名与门前照片时，不直接退款，应向买家出示签收证明并提示 48 小时核实物流投递点。",
                )
            ],
        ),
        handoff={
            "suggested_action": "investigate",
            "risk_flags": [],
            "summary_zh": "规则引擎 R4 命中妥投争议，黄色确认档，待人工点击一键发送签收核实话术。",
        },
        created_at=now - timedelta(hours=5),
    )
    c2.add_evidence(EvidenceType.MESSAGE_TEXT, {"text": "Tracking says delivered 2 days ago, but I never received my package at the front door."})
    c2.add_evidence(EvidenceType.TRACKING_EVENTS, {
        "carrier": "UPS",
        "tracking_number": "1Z999AA10123456789",
        "events": [
            {"event_type": "picked_up", "occurred_at": (now - timedelta(days=5)).isoformat(), "location": "Los Angeles, CA"},
            {"event_type": "in_transit", "occurred_at": (now - timedelta(days=3)).isoformat(), "location": "Dallas Hub, TX"},
            {"event_type": "delivered", "occurred_at": (now - timedelta(days=2)).isoformat(), "location": "Austin, TX (Front Porch)", "proof": {"signature": "M.LEE", "address": "104 Oak St", "photo": True}},
        ],
    })
    c2.add_evidence(EvidenceType.LOGISTICS_EVENT, {
        "delivered": True,
        "delivered_at": (now - timedelta(days=2)).isoformat(),
        "time_in_transit_days": 3,
        "has_external_tracking": True,
        "delivery_proof": {"signature": "M.LEE", "address": "104 Oak St, Austin TX", "photo": True},
        "anomalies": [{"type": "delivered_but_claimed_lost", "reason": "系统显示妥投且含照片，买家声明未收到"}],
    })
    c2.add_evidence(EvidenceType.POLICY_CITATION, {
        "policy_id": "amz-us-pod-dispute-3.2",
        "relevance": "签收争议处理",
        "content": "有签收凭证时先发送带签名与地址的追踪说明请买家确认。",
    })

    c3 = Case(
        id=uuid4(),
        case_no="CASE-202612-0003",
        store_id="us-main",
        channel=Channel.RETURN_REQUEST,
        channel_ref="RET-US-77889",
        order_number="113-7788990-1234567",
        platform="amazon",
        issue_type="quality",
        liability="seller",
        status=CaseStatus.AWAITING_HUMAN,
        risk_score=0.78,
        risk_band=RiskBand.RED,
        verdict=Verdict(
            issue_type="quality",
            liability="seller",
            confidence=0.88,
            suggested_action="partial_refund",
            needs_human=True,
            source="llm",
            reason_zh="台灯调光按键轻微瑕疵，但系统识别到该买家近 7 天已有 4 次售后记录且曾多次威胁差评，触发 G2 买家风控硬闸门，禁止自动批退。",
            reason_en="Minor dimmer defect, but buyer history shows 4 claims in 7d and bad review flag (G2).",
            policy_citations=[PolicyCitation(policy_id="amz-us-abuse-guard-6.0", relevance="恶意高频退货拦截", content="近 7 天频繁发起售后且历史退货率偏高买家，须人工核验实物退回后再处理。")],
        ),
        handoff={
            "suggested_action": "partial_refund",
            "suggested_amount": 18.5,
            "risk_flags": ["G2"],
            "summary_zh": "命中 G2 防薅羊毛闸门（近7天4次售后），建议审核后执行部分退款或拒绝。",
        },
        created_at=now - timedelta(hours=8),
    )
    c3.add_evidence(EvidenceType.MESSAGE_TEXT, {"text": "The desk lamp dimmer button feels loose, refund me now or I want extra compensation."})
    c3.add_evidence(EvidenceType.BUYER_PROFILE, {
        "customer_id": "CUST-1005",
        "cases_7d": 4,
        "cases_30d": 6,
        "a2z_count_90d": 2,
        "refund_rate_90d": 0.42,
        "bad_review_flag": True,
    })

    c4 = Case(
        id=uuid4(),
        case_no="CASE-202612-0004",
        store_id="de-main",
        channel=Channel.BUYER_MESSAGE,
        channel_ref="MSG-DE-44556",
        order_number="302-4455667-8901234",
        platform="amazon",
        issue_type="lost",
        liability="seller",
        status=CaseStatus.CLOSED,
        risk_score=0.18,
        risk_band=RiskBand.GREEN,
        verdict=Verdict(
            issue_type="lost",
            liability="seller",
            confidence=0.98,
            suggested_action="refund",
            needs_human=False,
            source="rule",
            reason_zh="德语消息翻译后确认未收货，物流规则引擎检测到转运停滞已超 7 天（stalled_7d），金额 $24.99 低于阈值，已按规则全自动全额退款并关闭。",
            reason_en="Shipment stalled over 7 days; low risk auto-refund executed.",
            policy_citations=[PolicyCitation(policy_id="amz-de-stalled-7d-1.4", relevance="德国站转运停滞自动赔付")],
        ),
        handoff={"suggested_action": "refund", "suggested_amount": 24.99, "summary_zh": "规则引擎 R2 自动执行全额退款 $24.99（已关闭）"},
        created_at=now - timedelta(days=1, hours=3),
        closed_at=now - timedelta(days=1, hours=2),
    )
    c4.add_evidence(EvidenceType.MESSAGE_TEXT, {"text": "Ich habe meine Bestellung noch nicht erhalten, zwei Wochen keine Aktualisierung."})
    c4.add_evidence(EvidenceType.LOGISTICS_EVENT, {
        "delivered": False,
        "time_in_transit_days": 14,
        "has_external_tracking": True,
        "anomalies": [{"type": "stalled_7d", "reason": "德国 DHL 分拨中心停滞 14 天无更新"}],
    })
    c4.add_evidence(EvidenceType.LLM_CALL, {"tool": "translate", "ok": True, "ms": 210, "chars_in": 78, "chars_out": 64})

    c5 = Case(
        id=uuid4(),
        case_no="CASE-202612-0005",
        store_id="us-main",
        channel=Channel.BUYER_MESSAGE,
        channel_ref="MSG-US-12345",
        order_number="113-1234567-8901234",
        platform="amazon",
        issue_type="damaged",
        liability="seller",
        status=CaseStatus.CLOSED,
        risk_score=0.14,
        risk_band=RiskBand.GREEN,
        verdict=Verdict(
            issue_type="damaged",
            liability="seller",
            confidence=0.96,
            suggested_action="replacement",
            needs_human=False,
            source="rule",
            reason_zh="收货 2 天内（宽限期 3 天内）报告手机壳边角开裂，照片识别高置信清晰破损，仓库有现货，已自动创建补发单并通知买家。",
            reason_en="Within grace window with clear crack photo; auto-replacement dispatched.",
            policy_citations=[PolicyCitation(policy_id="amz-us-return-5.1", relevance="低值配件破损优先补发")],
        ),
        handoff={"suggested_action": "replacement", "suggested_sku": "CASE-IP16-BLK", "summary_zh": "绿色低风险自动补发 CASE-IP16-BLK（已关闭）"},
        created_at=now - timedelta(days=2),
        closed_at=now - timedelta(days=2) + timedelta(minutes=8),
    )
    c5.add_evidence(EvidenceType.IMAGE_ANALYSIS, {
        "has_damage": True,
        "damage_type": "corner_crack",
        "damage_severity": "clear",
        "confidence": 0.94,
        "image_ref": "cracked_case_01.jpg",
        "summary_en": "Clear diagonal crack on top-right corner of phone case.",
    })

    c6 = Case(
        id=uuid4(),
        case_no="CASE-202612-0006",
        store_id="shopify-eu",
        channel=Channel.EMAIL,
        channel_ref="EM-SHOP-8801",
        order_number=None,
        platform="other",
        issue_type="other",
        liability="undetermined",
        status=CaseStatus.ESCALATED,
        risk_score=0.81,
        risk_band=RiskBand.RED,
        verdict=Verdict(
            issue_type="other",
            liability="undetermined",
            confidence=0.35,
            suggested_action="escalate",
            needs_human=True,
            source="rule",
            reason_zh="买家邮件引用的历史回复链包含多个订单号且未命中平台订单库，禁止模型猜测订单号；已生成回信草稿等待人工核实。",
            reason_en="Ambiguous order numbers in reply chain; auto-reply suppressed, escalated to human.",
        ),
        handoff={
            "suggested_action": "escalate",
            "risk_flags": ["G3", "G4"],
            "error": "email_drafted: 候选订单号 113-9988776-5432109 查无记录",
            "summary_zh": "多订单号混杂无法定位，草拟回信询问邮件已保留草稿，待人工核对后处理。",
        },
        created_at=now - timedelta(hours=1),
    )
    c6.add_evidence(EvidenceType.MESSAGE_TEXT, {
        "kind": "draft_email_reply",
        "to": "buyer.eu@example.com",
        "text": "Hello, could you please double-check and share the exact 17-digit order number for this item so we can look into it right away?",
    })

    return [c1, c2, c3, c4, c5, c6]


def _sha256_pw(password: str) -> str:
    return f"sha256:{hashlib.sha256(password.encode('utf-8')).hexdigest()}"


_DEMO_ACCOUNTS_SPEC: list[tuple[str, str, str, str, str, str]] = [
    ("admin", "admin123", "admin", "*", "全店管理员", "全店铺读写 + 双人终审"),
    ("us_supervisor", "super123", "supervisor", "us-main", "美区主管", "us-main 店铺 + 高额双人二审"),
    ("us_agent", "agent123", "agent", "us-main", "美区客服专员", "仅看 us-main 店铺，高额单需主管复核"),
    ("viewer", "viewer123", "viewer", "*", "只读审计员", "全店铺只读查看，不可执行人工确认"),
]


def _build_demo_auth_users() -> dict[str, dict[str, str]]:
    return {
        username: {
            "user_id": username,
            "password": _sha256_pw(password),
            "role": role,
            "store_id": store_id,
            "display_name": display_name,
        }
        for username, password, role, store_id, display_name, _desc in _DEMO_ACCOUNTS_SPEC
    }


def _build_demo_account_cards() -> list[dict[str, str]]:
    return [
        {
            "username": username,
            "password": password,
            "role": role,
            "store_id": store_id,
            "display_name": display_name,
            "description": desc,
        }
        for username, password, role, store_id, display_name, desc in _DEMO_ACCOUNTS_SPEC
    ]


def build_demo_app() -> FastAPI:
    cases = _seed_demo_cases()
    repo = DemoCaseRepository(cases)
    ports = DemoPorts()
    action_repo = MemoryActionRepository()
    executor = Executor(ports=ports, action_repo=action_repo)
    settings = Settings(
        app_env="development",
        auth_enabled=True,
        auth_jwt_secret="demo-workbench-hs256-secret-key-2026",
        auth_jwt_issuer="asda-workbench",
        auth_jwt_audience="asda-api",
        dual_approval_enabled=True,
        dual_approval_threshold=100.0,
        database_url="sqlite+aiosqlite:///:memory:",
    )

    @asynccontextmanager
    async def _noop_session():
        yield None

    app = create_app(
        session_factory=_noop_session,
        ports=ports,
        executor=executor,
        settings=settings,
    )
    app.state.repo = repo
    app.state.auth_users = _build_demo_auth_users()
    app.state.demo_accounts = _build_demo_account_cards()

    # 移除原 weekly 路由并将演示 weekly 路由置顶，确保离线内存模式下直接汇总内存案件
    app.router.routes = [
        r for r in app.router.routes if getattr(r, "path", "") != "/api/v1/reports/weekly"
    ]

    @app.get("/api/v1/reports/weekly")
    async def demo_weekly_report(user: CurrentUser, format: str = Query("json")) -> Any:
        all_items = await repo.list(limit=200)
        if user.store_id != "*":
            all_items = [item for item in all_items if item.store_id == user.store_id]
        by_issue: dict[str, int] = {}
        by_channel: dict[str, int] = {}
        refund_sum = 0.0
        auto_closed = 0
        human_cnt = 0
        for item in all_items:
            it = str(item.issue_type or "other")
            ch = str(item.channel)
            by_issue[it] = by_issue.get(it, 0) + 1
            by_channel[ch] = by_channel.get(ch, 0) + 1
            if item.status == CaseStatus.CLOSED:
                auto_closed += 1
            else:
                human_cnt += 1
            amt = (item.handoff or {}).get("suggested_amount")
            if item.status == CaseStatus.CLOSED and isinstance(amt, (int, float)):
                refund_sum += float(amt)

        end_d = date.today()
        start_d = end_d - timedelta(days=6)
        if format == "csv":
            lines = ["issue_type,count"] + [f"{k},{v}" for k, v in by_issue.items()]
            return Response(
                content="\n".join(lines) + "\n",
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="weekly_report_{end_d.isoformat()}.csv"'},
            )
        return {
            "report": {
                "week_start": start_d.isoformat(),
                "week_end": end_d.isoformat(),
                "total_cases": len(all_items),
                "auto_closed": auto_closed,
                "human_reviewed": human_cnt,
                "total_refund_amount": round(refund_sum, 2),
                "by_issue_type": by_issue,
                "by_channel": by_channel,
            }
        }

    # 确保新注册的 demo_weekly_report 位于路由表最前面
    app.router.routes.insert(0, app.router.routes.pop())

    return app


app = build_demo_app()

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)

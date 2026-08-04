"""端到端演示：真实 MockSpApiConnector + 流水线跑完 mock 站内信事件。

前置：mock 服务器在 8100 端口运行（make mock）。
LLM：若 .env 配置了 ASDA_LLM_API_KEY 则用真实 LLMClient；否则用内置最小
stub（仅演示用——规则引擎覆盖的场景（破损/丢件/地址/争议）不需要 LLM）。

用法：.venv/bin/python scripts/demo.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

from asda_connectors import MockSpApiConnector
from asda_core.config import get_settings
from asda_core.models import Verdict
from asda_core.templates import TemplateStore
from asda_executors import Executor
from asda_llm import build_llm_client
from asda_pipeline import Pipeline
from asda_rag import EmbeddingClient, PolicyRetriever
from asda_repo import ActionRepository, CaseRepository, create_engine, create_session_factory


class MinimalStubLLM:
    """演示用最小替身：不触网。生产请用 LLMClient（ASDA_LLM_API_KEY）。"""

    async def translate(self, text: str, target_lang: str = "en") -> str:
        return text

    async def analyze_image(self, image_bytes: bytes) -> dict[str, Any]:
        return {"has_damage": False, "damage_type": None, "damage_severity": None,
                "package_damage_visible": False, "confidence": 0.3, "summary_en": "stub"}

    async def normalize_tracking_events(self, raw_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{"index": e["index"], "event_type": "unknown", "reason": "stub"} for e in raw_events]

    async def draft_email_reply(self, buyer_message_en: str, context: str = "") -> str:
        return "Thank you for contacting us. We could not locate your order from the email. Please reply with your order number so we can assist. (stub)"

    async def analyze_signals(self, text: str) -> dict[str, Any]:
        return {"reports_lost": False, "reports_damage": False, "wants_return": False,
                "address_error": False, "refused": False, "threatens_review": False, "issue_hint": ""}

    async def extract_policy_query(self, buyer_message_en: str, category: str | None = None) -> dict[str, Any]:
        return {"query": buyer_message_en[:80], "category_hint": category}

    async def adjudicate(self, **kwargs: Any) -> Verdict:
        return Verdict(issue_type="other", liability="undetermined", confidence=0.3,
                       suggested_action="escalate", needs_human=True,
                       reason_zh="规则未命中，演示 stub 转人工（生产走真实 LLM）。", source="llm")


def _buyer_from_flags(flags: list[str] | None) -> dict[str, float] | None:
    """从消息 flags 解析买家画像（如 'buyer_history: a2z_count_90d=3, refund_rate_90d=0.35'）。"""
    for f in flags or []:
        if f.startswith("buyer_history:") and ":" in f:
            kv: dict[str, float] = {}
            for part in f.split(":", 1)[1].split(","):
                k, _, v = part.strip().partition("=")
                if v:
                    try:
                        kv[k.strip()] = float(v)
                    except ValueError:
                        pass
            return kv or None
    return None


async def main() -> int:
    settings = get_settings()
    ports = MockSpApiConnector(base_url=settings.mock_base_url)
    try:
        llm = build_llm_client(settings)
        print(f"LLM: {settings.llm_provider} 客户端（已配置 key）")
    except Exception:
        llm = MinimalStubLLM()
        print("LLM: 演示 stub（未配置 ASDA_LLM_API_KEY）")

    # 持久化链路：Case 落库 + 动作执行器（actions 表）+ RAG 政策检索
    engine = create_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    repo = CaseRepository(session_factory)
    rag = PolicyRetriever(session_factory, EmbeddingClient(settings), threshold=settings.rag_threshold)
    executor = Executor(ports=ports, action_repo=ActionRepository(session_factory), templates=TemplateStore(settings.templates_dir))
    pipeline = Pipeline(ports=ports, llm=llm, settings=settings, repo=repo, rag=rag, executor=executor)

    # 政策库为空时自动入库（测试隔离/手工清库后 demo 仍完整；幂等，已有则跳过）
    from asda_rag import EmbeddingClient as _EC
    from asda_rag import ingest_policies as _ingest
    from asda_rag import load_policies_file
    async with session_factory() as _s:
        from asda_repo.orm import PolicyDocumentORM
        from sqlalchemy import func, select
        _n = (await _s.execute(select(func.count()).select_from(PolicyDocumentORM))).scalar()
    if _n == 0:
        inserted = await _ingest(session_factory, load_policies_file(Path("data/fixtures/policies.json")), _EC(settings))
        print(f"政策库为空，已自动入库 {inserted} 条政策（RAG 检索/政策原文依赖）\n")

    # 三路入站：站内信 + A-to-Z 索赔 + FBA 退货申请（统一归一化为事件）
    events: list[dict[str, Any]] = []
    messages = await ports.poll_messages()
    for m in messages:
        events.append({
            "store_id": "us-main",
            "channel": m["channel"],
            "channel_ref": m["message_id"],
            "received_at": m["sent_at"],
            "text": m["text"],
            "attachments": m.get("attachments", []),
            "order_hint": m.get("order_hint"),
            "buyer": _buyer_from_flags(m.get("flags")),
        })
    for c in await ports.poll_claims():
        events.append({
            "store_id": "us-main",
            "channel": "a2z_claim",
            "channel_ref": c["claim_id"],
            "received_at": c["filed_at"],
            "text": f"A-to-Z claim: {c['buyer_claim']}, amount {c['amount']} {c['currency']}",
            "order_hint": c["order_number"],
        })
    for r in await ports.poll_returns():
        events.append({
            "store_id": "us-main",
            "channel": "return_request",
            "channel_ref": f"ret_{r['order_id']}",
            "received_at": r["created_at"],
            "text": f"FBA return request: reason code {r['return_reason_code']}",
            "order_hint": r["order_id"],
            "return_reason_code": r["return_reason_code"],
        })
    n_claims = len(await ports.poll_claims())
    print(f"从 mock 服务器拉取 {len(events)} 条事件（站内信 {len(messages)} / A2Z {n_claims} / 退货 {len(events) - len(messages) - n_claims}）\n")
    print(f"{'事件':<16}{'渠道':<12}{'状态':<16}{'档位':<8}{'判定':<26}{'动作'}")
    print("-" * 84)

    for ev in events:
        state = await pipeline.run(ev)
        case = state["case"]
        if state.get("skip"):
            print(f"{ev['channel_ref']:<16}{ev['channel']:<12}{'已存在(幂等跳过)':<16}   （该事件已有终态 case，不重复处理）")
            continue
        verdict = state.get("verdict")
        liability = verdict.liability.value if verdict else "-"
        action = verdict.suggested_action if verdict else "-"
        band = state.get("band").value if state.get("band") else "-"
        print(f"{ev['channel_ref']:<16}{ev['channel']:<12}{case.status.value:<16}{band:<8}"
              f"{case.issue_type.value + '/' + liability if case.issue_type else '-':<26}{action}")
    print("\n演示完成：结果已落库（cases/actions），可用 API 查询：")
    print("  curl localhost:8000/api/v1/cases")
    print("  curl localhost:8000/api/v1/cases/{id}/handoff")
    await engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

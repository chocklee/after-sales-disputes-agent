"""轮询调度器入口：持续拉取店铺邮件（IMAP）/ 站内信 / 退货工单 / A2Z 索赔 → 裁决流水线。

真实组件装配（与 scripts/demo.py 同一套生产依赖）：
- 渠道：MockSpApiConnector（mock_server，接口形状同 SP-API）+ ImapEmailConnector（mailpit/真实邮箱）
- 流水线：Pipeline（Case 落库 + RAG + 执行器）
- 游标：poll_cursors 表持久化（DB 不可用降级内存，重启从头拉）

用法：
    make mock                              # 先起 mock 服务器（8100）+ mailpit（1143）+ postgres
    .venv/bin/python scripts/scheduler.py --once        # 单轮跑完（cron 友好）
    .venv/bin/python scripts/scheduler.py               # 常驻循环（A2Z 60s / 其余 300s，可配）
"""

from __future__ import annotations

import argparse
import asyncio
import signal
import sys
from pathlib import Path
from typing import Any

from asda_connectors import (
    ImapEmailConnector,
    MailpitConnector,
    MemoryCursorStore,
    MemoryLock,
    MockSpApiConnector,
    PollChannel,
    PollingScheduler,
    PostgresAdvisoryLock,
    create_task_queue,
)
from asda_core.config import get_settings
from asda_core.logging import get_logger, kv, setup_logging
from asda_core.templates import TemplateStore
from asda_executors import Executor
from asda_llm import build_llm_client
from asda_pipeline import Pipeline
from asda_rag import EmbeddingClient, PolicyRetriever
from asda_repo import ActionRepository, CaseRepository, DbCursorStore, create_engine, create_session_factory

# scripts/ 不是包：直接复用 demo.py 的最小演示 LLM 替身（未配 key 时用）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from demo import MinimalStubLLM, _buyer_from_flags  # noqa: E402

logger = get_logger("asda.scheduler.entry")


def _normalize_event(channel_name: str, item: dict[str, Any]) -> dict[str, Any]:
    """渠道原始项 → 归一化事件（与 demo.py 同一 schema：channel/channel_ref/text/order_hint...）。"""
    if channel_name == "messages":
        return {
            "store_id": "us-main",
            "channel": item["channel"],
            "channel_ref": item["message_id"],
            "received_at": item["sent_at"],
            "text": item["text"],
            "attachments": item.get("attachments", []),
            "order_hint": item.get("order_hint"),
            "buyer": _buyer_from_flags(item.get("flags")),
        }
    if channel_name == "claims":
        return {
            "store_id": "us-main",
            "channel": "a2z_claim",
            "channel_ref": item["claim_id"],
            "received_at": item["filed_at"],
            "text": f"A-to-Z claim: {item['buyer_claim']}, amount {item['amount']} {item['currency']}",
            "order_hint": item["order_number"],
        }
    # returns
    return {
        "store_id": "us-main",
        "channel": "return_request",
        "channel_ref": f"ret_{item['order_id']}",
        "received_at": item["created_at"],
        "text": f"FBA return request: reason code {item['return_reason_code']}",
        "order_hint": item["order_id"],
        "return_reason_code": item["return_reason_code"],
    }


def _http_channel(name: str, ports: MockSpApiConnector, interval_s: int, priority: int,
                  cursor_key: str | None) -> PollChannel:
    """Mock/SP-API HTTP 通道：updated_after 游标 = 上一批事件最大 received_at。"""
    state: dict[str, str | None] = {"last_cursor": None}

    async def poll(cursor: str | None) -> list[dict[str, Any]]:
        if name == "claims":
            raw = await ports.poll_claims()
        elif name == "messages":
            raw = await ports.poll_messages(updated_after=cursor)
        else:
            raw = await ports.poll_returns(updated_after=cursor)
        events = [_normalize_event(name, item) for item in raw]
        if events:
            state["last_cursor"] = max(ev["received_at"] for ev in events)
        return events

    return PollChannel(
        name=name,
        poll_fn=poll,
        interval_s=interval_s,
        priority=priority,
        cursor_key=cursor_key,
        cursor_getter=lambda: state["last_cursor"],
    )


async def _ensure_policies(session_factory: Any, settings: Any) -> None:
    """政策库为空时自动入库（RAG 检索/政策原文依赖；幂等，已有则跳过）。"""
    from asda_rag import EmbeddingClient as _EC
    from asda_rag import ingest_policies as _ingest
    from asda_rag import load_policies_file
    from asda_repo.orm import PolicyDocumentORM
    from sqlalchemy import func, select

    async with session_factory() as s:
        n = (await s.execute(select(func.count()).select_from(PolicyDocumentORM))).scalar()
    if n == 0:
        inserted = await _ingest(session_factory, load_policies_file(Path("data/fixtures/policies.json")), _EC(settings))
        logger.info(f"scheduler.policies_auto_ingested {kv(count=inserted)}")


def build_channels(settings, ports, email_connector) -> list[PollChannel]:
    channels = [
        # A2Z 索赔：最高优先 + 最短间隔（72h 响应时限）
        _http_channel("claims", ports, settings.scheduler_claims_interval_s, priority=0, cursor_key=None),
        _http_channel("messages", ports, settings.scheduler_poll_interval_s, priority=5, cursor_key="messages"),
        _http_channel("returns", ports, settings.scheduler_poll_interval_s, priority=5, cursor_key="returns"),
    ]
    if email_connector is not None:
        channels.append(PollChannel(
            name="email",
            # ImapEmailConnector 内部管理 UID 游标，poll 不收外部 cursor 参数 → 包装掉
            poll_fn=lambda cursor: email_connector.poll(),
            ack_fn=email_connector.ack,
            interval_s=settings.scheduler_poll_interval_s,
            priority=5,
            cursor_key="email",
            # 注意：必须是闭包——直接传 email_connector.cursor 会把 property 的当前值
            # （poll 前恒为 None）当回调，导致游标永不保存
            cursor_getter=lambda: email_connector.cursor,
            cursor_setter=email_connector.set_cursor,
        ))
    return channels


async def main() -> int:
    settings = get_settings()
    setup_logging(settings.log_level, log_format=settings.log_format)
    parser = argparse.ArgumentParser(description="售后纠纷 Agent 轮询调度器")
    parser.add_argument("--once", action="store_true", help="单轮跑完退出（cron 友好）；默认常驻循环")
    parser.add_argument("--no-email", action="store_true", help="跳过 IMAP 邮件通道（未起 mailpit 时用）")
    args = parser.parse_args()

    ports = MockSpApiConnector(base_url=settings.mock_base_url)
    try:
        llm = build_llm_client(settings)
        logger.info(f"scheduler.llm_ready {kv(provider=settings.llm_provider)}")
    except Exception:  # noqa: BLE001
        llm = MinimalStubLLM()
        logger.info("scheduler.llm_stub_mode reason=missing_api_key")

    engine = create_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_s,
        pool_recycle=settings.db_pool_recycle_s,
    )
    session_factory = create_session_factory(engine)
    repo = CaseRepository(session_factory)
    rag = PolicyRetriever(session_factory, EmbeddingClient(settings), threshold=settings.rag_threshold)
    executor = Executor(ports=ports, action_repo=ActionRepository(session_factory),
                        templates=TemplateStore(settings.templates_dir))
    pipeline = Pipeline(ports=ports, llm=llm, settings=settings, repo=repo, rag=rag, executor=executor)

    # 政策库为空自动入库（demo.py 同款守卫）
    try:
        await _ensure_policies(session_factory, settings)
    except Exception:  # noqa: BLE001
        pass

    # 游标持久化 + 分布式锁：DB 可用使用 PostgresAdvisoryLock，否则内存降级
    dist_lock: Any
    try:
        cursor_store: Any = DbCursorStore(session_factory)
        await cursor_store.get("__probe__")
        dist_lock = PostgresAdvisoryLock(session_factory)
        logger.info("scheduler.persistence db=postgres lock=advisory")
    except Exception:  # noqa: BLE001
        cursor_store = MemoryCursorStore()
        dist_lock = MemoryLock()
        logger.info("scheduler.persistence db=memory lock=memory")

    email_connector = None
    if not args.no_email:
        if settings.email_connector_type == "imap":
            # 生产：真实邮箱 IMAP（UID 游标增量）
            email_connector = ImapEmailConnector(
                host=settings.email_imap_host, port=settings.email_imap_port,
                user=settings.email_imap_user, password=settings.email_imap_password,
                folder=settings.email_imap_folder, ssl=settings.email_imap_ssl,
            )
        else:
            # 开发：mailpit HTTP API（mailpit 无 IMAP——GitHub issue #52）
            email_connector = MailpitConnector(base_url=settings.mailpit_base_url)

    channels = build_channels(settings, ports, email_connector)
    logger.info(
        f"scheduler.start {kv(channels=','.join(c.name for c in channels), once=args.once or settings.scheduler_once)}"
    )

    task_queue = (
        create_task_queue(
            settings.queue_backend,
            redis_url=settings.redis_url,
            stream_key=settings.redis_stream_key,
            group=settings.redis_consumer_group,
        )
        if settings.queue_backend != "inline"
        else None
    )

    scheduler = PollingScheduler(
        channels,
        handler=pipeline.run,
        cursor_store=cursor_store,
        a2z_response_hours=settings.a2z_response_hours,
        lock=dist_lock,
        task_queue=task_queue,
    )

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, scheduler.request_stop)
        except NotImplementedError:
            signal.signal(sig, lambda _s, _f: scheduler.request_stop())

    try:
        await scheduler.run(once=args.once or settings.scheduler_once)
    finally:
        if task_queue is not None:
            await task_queue.close()
        if email_connector is not None:
            try:
                await email_connector.close()
            except Exception:  # noqa: BLE001
                logger.exception("scheduler.email_close_failed")
        await engine.dispose()
    logger.info(f"scheduler.exit {kv(once=args.once or settings.scheduler_once)}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

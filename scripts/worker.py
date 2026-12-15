"""独立 Worker 消费入口：从 Redis Streams / 内存队列拉取事件并执行裁决流水线。

用法：
    ASDA_QUEUE_BACKEND=redis ASDA_REDIS_URL=redis://localhost:6379/0 .venv/bin/python scripts/worker.py
"""

from __future__ import annotations

import asyncio
import signal
import sys
from pathlib import Path

from asda_connectors import EventWorker, MockSpApiConnector, create_task_queue
from asda_core.config import get_settings
from asda_core.logging import get_logger, setup_logging
from asda_core.templates import TemplateStore
from asda_executors import Executor
from asda_llm import build_llm_client
from asda_pipeline import Pipeline
from asda_rag import EmbeddingClient, PolicyRetriever
from asda_repo import ActionRepository, CaseRepository, create_engine, create_session_factory

sys.path.insert(0, str(Path(__file__).resolve().parent))
from demo import MinimalStubLLM  # noqa: E402

logger = get_logger("asda.worker")


async def main() -> int:
    settings = get_settings()
    setup_logging(settings.log_level, log_format=settings.log_format)

    ports = MockSpApiConnector(base_url=settings.mock_base_url)
    try:
        llm = build_llm_client(settings)
    except Exception:  # noqa: BLE001
        llm = MinimalStubLLM()
        logger.info("worker.llm_stub_mode reason=missing_api_key")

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
    executor = Executor(
        ports=ports,
        action_repo=ActionRepository(session_factory),
        templates=TemplateStore(settings.templates_dir),
    )
    pipeline = Pipeline(ports=ports, llm=llm, settings=settings, repo=repo, rag=rag, executor=executor)

    queue = create_task_queue(
        settings.queue_backend if settings.queue_backend != "inline" else "memory",
        redis_url=settings.redis_url,
        stream_key=settings.redis_stream_key,
        group=settings.redis_consumer_group,
    )
    worker = EventWorker(queue, pipeline.run)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, worker.request_stop)
        except NotImplementedError:
            signal.signal(sig, lambda _s, _f: worker.request_stop())

    try:
        await worker.run()
    finally:
        await queue.close()
        await engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

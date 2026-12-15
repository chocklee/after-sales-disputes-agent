"""异步任务队列抽象与 Producer/Worker 解耦组件（Memory / Redis Streams）。"""

from __future__ import annotations

import asyncio
import importlib
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from asda_core.logging import get_logger, kv

logger = get_logger("asda.queue")


@dataclass(slots=True)
class QueueMessage:
    """队列消费消息封装。"""

    message_id: str
    payload: dict[str, Any]


class TaskQueue(Protocol):
    """事件异步队列协议：Scheduler 入队，Worker 消费并按成功回执。"""

    async def enqueue(self, payload: dict[str, Any]) -> str: ...

    async def dequeue(self, *, block_ms: int = 500) -> QueueMessage | None: ...

    async def ack(self, message_id: str) -> None: ...

    async def close(self) -> None: ...


class MemoryTaskQueue:
    """进程内异步队列（单机解耦测试与轻量后台 Worker 模式）。"""

    def __init__(self, maxsize: int = 0) -> None:
        self._queue: asyncio.Queue[QueueMessage] = asyncio.Queue(maxsize=maxsize)
        self._seq = 0
        self.acked: set[str] = set()

    async def enqueue(self, payload: dict[str, Any]) -> str:
        self._seq += 1
        msg_id = f"mem-{self._seq}"
        await self._queue.put(QueueMessage(message_id=msg_id, payload=dict(payload)))
        return msg_id

    async def dequeue(self, *, block_ms: int = 500) -> QueueMessage | None:
        timeout = max(0.01, block_ms / 1000.0)
        try:
            return await asyncio.wait_for(self._queue.get(), timeout=timeout)
        except TimeoutError:
            return None

    async def ack(self, message_id: str) -> None:
        self.acked.add(message_id)
        self._queue.task_done()

    async def close(self) -> None:
        return None


class RedisStreamsTaskQueue:
    """基于 Redis Streams + Consumer Group 的多 Worker 分布式任务队列。"""

    def __init__(
        self,
        redis_url: str,
        *,
        stream_key: str = "asda:events",
        group: str = "asda-workers",
        consumer: str = "worker-1",
        client: Any | None = None,
    ) -> None:
        self.redis_url = redis_url
        self.stream_key = stream_key
        self.group = group
        self.consumer = consumer
        self._client = client
        self._group_ready = False

    def _get_client(self) -> Any:
        if self._client is None:
            redis_async = importlib.import_module("redis.asyncio")
            self._client = redis_async.from_url(self.redis_url, decode_responses=True)
        return self._client

    async def _ensure_group(self) -> None:
        if self._group_ready:
            return
        client = self._get_client()
        try:
            await client.xgroup_create(self.stream_key, self.group, id="0", mkstream=True)
        except Exception as e:  # noqa: BLE001 — BUSYGROUP 表示消费组已存在
            if "BUSYGROUP" not in str(e):
                raise
        self._group_ready = True

    async def enqueue(self, payload: dict[str, Any]) -> str:
        await self._ensure_group()
        client = self._get_client()
        body = json.dumps(payload, ensure_ascii=False, default=str)
        msg_id = await client.xadd(self.stream_key, {"payload": body})
        return str(msg_id)

    async def dequeue(self, *, block_ms: int = 500) -> QueueMessage | None:
        await self._ensure_group()
        client = self._get_client()
        resp = await client.xreadgroup(
            groupname=self.group,
            consumername=self.consumer,
            streams={self.stream_key: ">"},
            count=1,
            block=block_ms,
        )
        if not resp:
            return None
        for _stream, entries in resp:
            for msg_id, fields in entries:
                raw = fields.get("payload") if isinstance(fields, dict) else "{}"
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8")
                data = json.loads(str(raw))
                return QueueMessage(message_id=str(msg_id), payload=data)
        return None

    async def ack(self, message_id: str) -> None:
        client = self._get_client()
        await client.xack(self.stream_key, self.group, message_id)

    async def close(self) -> None:
        if self._client is not None and hasattr(self._client, "aclose"):
            await self._client.aclose()


def create_task_queue(
    backend: str,
    *,
    redis_url: str = "",
    stream_key: str = "asda:events",
    group: str = "asda-workers",
    consumer: str = "worker-1",
) -> TaskQueue:
    """根据配置创建任务队列适配器。"""
    mode = (backend or "memory").strip().lower()
    if mode == "redis":
        if not redis_url:
            raise ValueError("queue_backend='redis' requires redis_url")
        return RedisStreamsTaskQueue(redis_url, stream_key=stream_key, group=group, consumer=consumer)
    return MemoryTaskQueue()


class EventWorker:
    """独立消费队列中的标准化事件并驱动裁决流水线，成功处理后才 ACK。"""

    def __init__(
        self,
        queue: TaskQueue,
        handler: Callable[[dict[str, Any]], Awaitable[Any]],
        *,
        poll_block_ms: int = 500,
    ) -> None:
        self.queue = queue
        self.handler = handler
        self.poll_block_ms = poll_block_ms
        self._stop_event = asyncio.Event()

    def request_stop(self) -> None:
        self._stop_event.set()

    async def run(self, *, max_messages: int | None = None) -> int:
        processed = 0
        while not self._stop_event.is_set():
            if max_messages is not None and processed >= max_messages:
                break
            msg = await self.queue.dequeue(block_ms=self.poll_block_ms)
            if msg is None:
                continue
            t0 = time.perf_counter()
            try:
                await self.handler(msg.payload)
                await self.queue.ack(msg.message_id)
                processed += 1
                logger.info(
                    f"worker.processed {kv(msg_id=msg.message_id, ms=round((time.perf_counter() - t0) * 1000))}"
                )
            except Exception:  # noqa: BLE001 — 单条事件异常不终止 Worker
                logger.exception(f"worker.failed {kv(msg_id=msg.message_id)}")
        return processed

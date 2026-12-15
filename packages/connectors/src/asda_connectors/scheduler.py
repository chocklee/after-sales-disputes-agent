"""PollingScheduler：多通道轮询调度器（需求 1：持续拉取邮件/退货工单/平台索赔）。

设计要点：
- A2Z 索赔最高优先（72h 响应时限）：priority=0，每轮先轮询先处理，带时限告警日志
- 每通道独立间隔 + 独立游标（断点续拉，崩溃恢复不丢不重）
- once 模式单轮跑完退出（cron 友好）；默认常驻循环
- 事件处理失败不 ack（下轮重试）；单事件异常不拖垮整轮
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from asda_core.logging import get_logger, kv

from asda_connectors.lock import DistributedLock
from asda_connectors.queue import TaskQueue

logger = get_logger("asda.scheduler")


class CursorStore(Protocol):
    """游标持久化（断点续拉）：DB 实现（poll_cursors 表）/ 内存实现。"""

    async def get(self, key: str) -> str | None: ...

    async def set(self, key: str, value: str) -> None: ...


class MemoryCursorStore:
    """进程内游标（DB 不可用时的降级，重启从头拉）。"""

    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self._data.get(key)

    async def set(self, key: str, value: str) -> None:
        self._data[key] = value


@dataclass
class PollChannel:
    """一个轮询通道：connector 适配 + 间隔 + 优先级 + 游标。

    poll_fn 接收持久化游标（str | None）→ 归一化事件列表；
    ack_fn 按 event_id 回执（None = 无需回执，如 mock claims 全量轮询）；
    cursor_getter/setter 用于 connector 内部游标与持久化游标互转（IMAP UID 游标）。
    """

    name: str
    poll_fn: Callable[[str | None], Awaitable[list[dict[str, Any]]]]
    ack_fn: Callable[[str], Awaitable[None]] | None = None
    interval_s: int = 300
    priority: int = 5  # 越小越先（A2Z = 0）
    cursor_key: str | None = None  # None = 游标不持久化
    cursor_getter: Callable[[], str | None] | None = None
    cursor_setter: Callable[[str | None], None] | None = None
    next_poll_at: float = 0.0  # 下次可轮询时间戳（epoch 秒）


class PollingScheduler:
    """多通道轮询循环：每轮按优先级处理到期的通道，事件交给 handler（流水线）。

    用法（once 单轮 / 常驻循环）：
        scheduler = PollingScheduler(channels=[...], handler=pipeline.run, cursor_store=store)
        await scheduler.run(once=True)     # cron：一轮退出
        await scheduler.run()              # 常驻：按间隔循环
    """

    def __init__(
        self,
        channels: list[PollChannel],
        handler: Callable[[dict[str, Any]], Awaitable[Any]],
        cursor_store: CursorStore | None = None,
        a2z_response_hours: int = 72,
        lock: DistributedLock | None = None,
        task_queue: TaskQueue | None = None,
    ) -> None:
        self.channels = {c.name: c for c in channels}
        self.handler = handler
        self.cursor_store = cursor_store or MemoryCursorStore()
        self.a2z_response_hours = a2z_response_hours
        self.lock = lock
        self.task_queue = task_queue
        self._stop_event = asyncio.Event()

    # ---------- 公开 API ----------

    def request_stop(self) -> None:
        """通知调度器在当前事件处理完成后优雅退出（SIGTERM/SIGINT 友好）。"""
        self._stop_event.set()

    async def run(self, once: bool = False) -> None:
        """轮询主循环。once=True 单轮跑完退出（cron）；False 常驻。"""
        # 启动时恢复各通道游标（崩溃恢复断点续拉）
        for ch in self.channels.values():
            await self._restore_cursor(ch)
        while not self._stop_event.is_set():
            await self._poll_due_channels()
            if once or self._stop_event.is_set():
                return
            await self._sleep_until_next()

    # ---------- 内部 ----------

    async def _restore_cursor(self, ch: PollChannel) -> None:
        if ch.cursor_key is None or ch.cursor_setter is None:
            return
        saved = await self.cursor_store.get(ch.cursor_key)
        if saved:
            ch.cursor_setter(saved)
            logger.info(f"scheduler.cursor_restored {kv(channel=ch.name, cursor=saved)}")

    async def _poll_due_channels(self) -> None:
        now = time.time()
        due = [ch for ch in self.channels.values() if ch.next_poll_at <= now]
        due.sort(key=lambda c: c.priority)  # A2Z(0) 永远先轮先处理
        for ch in due:
            if self._stop_event.is_set():
                break
            try:
                await self._poll_channel(ch)
            except Exception:  # noqa: BLE001 — 单通道故障不拖垮整轮
                logger.exception(f"scheduler.channel_failed {kv(channel=ch.name)}")
            finally:
                ch.next_poll_at = time.time() + ch.interval_s

    async def _poll_channel(self, ch: PollChannel) -> None:
        lock_key = f"asda:scheduler:{ch.name}"
        if self.lock is not None:
            acquired = await self.lock.try_acquire(lock_key)
            if not acquired:
                logger.info(f"scheduler.lock_busy {kv(channel=ch.name)}")
                return
        try:
            cursor = await self.cursor_store.get(ch.cursor_key) if ch.cursor_key else None
            if ch.cursor_setter is not None and cursor:
                ch.cursor_setter(cursor)
            events = await ch.poll_fn(cursor)
            if not events:
                return
            t0 = time.perf_counter()
            ok = 0
            failed = 0
            for ev in events:
                if self._stop_event.is_set():
                    break
                event_id = ev.get("event_id") or ev.get("channel_ref") or ""
                if ch.name == "claims":
                    self._log_claim_deadline(ev)
                try:
                    if self.task_queue is not None:
                        await self.task_queue.enqueue(ev)
                    else:
                        await self.handler(ev)
                    ok += 1
                    if ch.ack_fn is not None and event_id:
                        await ch.ack_fn(event_id)
                except Exception:  # noqa: BLE001 — 单事件失败不 ack，下轮重试
                    failed += 1
                    logger.exception(f"scheduler.event_failed {kv(channel=ch.name, event_id=event_id)}")
            # 游标持久化：仅整批全部成功且未中途停机时推进游标，避免静默丢单
            new_cursor = ch.cursor_getter() if ch.cursor_getter else None
            if ch.cursor_key and new_cursor:
                if failed == 0 and not self._stop_event.is_set():
                    await self.cursor_store.set(ch.cursor_key, new_cursor)
                else:
                    logger.warning(f"scheduler.cursor_held {kv(channel=ch.name, failed=failed, ok=ok)}")
            logger.info(f"scheduler.polled {kv(channel=ch.name, events=len(events), ok=ok, ms=round((time.perf_counter() - t0) * 1000))}")
        finally:
            if self.lock is not None:
                await self.lock.release(lock_key)

    def _log_claim_deadline(self, ev: dict[str, Any]) -> None:
        """A2Z 索赔响应时限告警：剩余 <24h 升 WARNING（最亏钱的点，需人盯）。"""
        try:
            filed = datetime.fromisoformat(str(ev.get("received_at", "")))
            if filed.tzinfo is None:
                filed = filed.replace(tzinfo=UTC)
            remaining_h = (filed + timedelta(hours=self.a2z_response_hours) - datetime.now(UTC)).total_seconds() / 3600
        except (ValueError, TypeError):
            return
        ref = ev.get("channel_ref") or ev.get("event_id") or ""
        if remaining_h <= 24:
            logger.warning(f"scheduler.a2z_deadline_urgent {kv(ref=ref, remaining_h=round(remaining_h, 1))}")
        else:
            logger.info(f"scheduler.a2z_deadline {kv(ref=ref, remaining_h=round(remaining_h, 1))}")

    async def _sleep_until_next(self) -> None:
        """睡到下一个通道到期（可被 request_stop 立即唤醒，避免 SIGTERM 延迟退出）。"""
        now = time.time()
        next_at = min((ch.next_poll_at for ch in self.channels.values()), default=now + 60)
        delay = max(0.1, next_at - now)
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
        except TimeoutError:
            pass

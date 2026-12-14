"""Mailpit 邮件 Connector：开发环境邮件轮询（mailpit 只有 SMTP + HTTP API，无 IMAP）。

mailpit 从未实现 IMAP（GitHub axllent/mailpit issue #52 长期 open），所以开发环境
用 HTTP API：GET /api/v1/messages 列出 + GET /api/v1/messages/{id}/raw 取原始
RFC822 → 复用 parse_email_message（与 IMAP 连接器同一解析/归一化逻辑）。

生产环境用 ImapEmailConnector（真实邮箱）；本类仅开发/演示。
游标 = 最大 received_at（ISO），poll 时客户端过滤增量；消息不删除（幂等去重兜底）。
"""

from __future__ import annotations

from typing import Any

import httpx
from asda_core.logging import get_logger, kv

from asda_connectors.email import parse_email_message

logger = get_logger("asda.connectors.mailpit")


class MailpitConnector:
    """mailpit HTTP API 邮件轮询（增量游标 + 与 IMAP 连接器相同的归一化事件）。"""

    def __init__(self, base_url: str = "http://localhost:8025", store_id: str = "us-main") -> None:
        self.base_url = base_url.rstrip("/")
        self.store_id = store_id
        self._last_cursor: str | None = None

    async def poll(self, cursor: str | None = None) -> list[dict[str, Any]]:
        """拉取新邮件：全量列表 + raw 解析，按 received_at 游标过滤增量。"""
        events: list[dict[str, Any]] = []
        async with httpx.AsyncClient() as client:
            resp = await client.get(f"{self.base_url}/api/v1/messages", timeout=10)
            resp.raise_for_status()
            summary = resp.json().get("messages", [])
            for item in summary:
                received = item.get("Created") or ""
                if self._last_cursor and received <= self._last_cursor:
                    continue  # 增量：跳过已见过的
                raw_resp = await client.get(f"{self.base_url}/api/v1/message/{item['ID']}/raw", timeout=10)
                if raw_resp.status_code != 200:
                    continue
                ev = parse_email_message(raw_resp.content)
                ev["event_id"] = f"mailpit-{item['ID']}"
                ev["store_id"] = self.store_id
                events.append(ev)

        if events:
            # mailpit 列表按时间降序（最新在前）→ 游标取最新一条
            self._last_cursor = max(events, key=lambda e: e.get("received_at", "")).get("received_at", "")
        logger.info(f"mailpit.polled {kv(count=len(events), cursor=self._last_cursor)}")
        return events

    async def ack(self, event_id: str) -> None:
        """mailpit 消息不删除、不标记（保留审计）；去重由游标 + 流水线幂等负责。"""

    async def close(self) -> None:
        """无常驻连接，提供统一 close 接口供调度器退出时调用。"""

    @property
    def cursor(self) -> str | None:
        return self._last_cursor

    def set_cursor(self, cursor: str | None) -> None:
        self._last_cursor = cursor

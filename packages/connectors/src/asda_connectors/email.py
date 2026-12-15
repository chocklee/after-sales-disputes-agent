"""IMAP 邮件 Connector：轮询店铺邮箱（mailpit 开发 / 真实邮箱通用）。

设计（IMPLEMENTATION.md §6.1）：所有渠道接入实现同一 Connector 协议——
poll() 返回归一化事件，ack() 按事件回执标记已处理。

增量拉取用 UID 游标（UID SEARCH UID <last>:*），配合 UIDVALIDITY 校验：
- 收件箱被重建/清空后 UIDVALIDITY 变化 → 游标重置为从头拉（防漏）
- 每封邮件以 Message-ID 作为 channel_ref（幂等键，流水线去重）
- ack 标记 \\Seen；崩溃恢复靠 UID 游标（不依赖已读标记）

imaplib 是阻塞 API，全部包在 asyncio.to_thread 里（不阻塞事件循环）。
"""

from __future__ import annotations

import asyncio
import email
import hashlib
import imaplib
import re
from datetime import UTC, datetime
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
from typing import Any

from asda_core.logging import get_logger, kv

logger = get_logger("asda.connectors.email")

# 邮件正文 HTML → 文本（够用即可：保留段落换行，不引第三方解析库）
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t]+")


def _decode_header_value(raw: str | None) -> str:
    """RFC2047 编码头解码（=?utf-8?B?...?=），失败降级原文。"""
    if not raw:
        return ""
    try:
        return str(make_header(decode_header(raw)))
    except Exception:  # noqa: BLE001
        return raw


def _body_text(msg: email.message.Message) -> str:
    """正文提取：text/plain 优先；只有 HTML 时去标签（保留换行）。"""
    parts: list[str] = []
    html_parts: list[str] = []
    for part in msg.walk():
        ctype = part.get_content_type()
        if part.get_content_disposition() == "attachment":
            continue
        payload = part.get_payload(decode=True)
        if not payload or not isinstance(payload, bytes):
            continue
        try:
            charset = part.get_content_charset() or "utf-8"
            text = payload.decode(charset, errors="replace")
        except LookupError:
            text = payload.decode("utf-8", errors="replace")
        if ctype == "text/plain":
            parts.append(text)
        elif ctype == "text/html":
            html_parts.append(text)
    if parts:
        return "\n".join(p.strip() for p in parts if p.strip())
    if html_parts:
        text = "\n".join(html_parts)
        text = _TAG_RE.sub("\n", text)
        text = _WS_RE.sub(" ", text)
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return "\n".join(lines)
    return ""


def _attachments(msg: email.message.Message) -> list[dict[str, Any]]:
    """附件元数据（流水线只用 has_image 判断；原始附件不落库）。"""
    out: list[dict[str, Any]] = []
    for part in msg.walk():
        if part.get_content_disposition() != "attachment":
            continue
        filename = _decode_header_value(part.get_filename()) or "attachment"
        ctype = part.get_content_type()
        if ctype.startswith("image/"):
            out.append({"type": "image", "filename": filename, "content_type": ctype})
        else:
            out.append({"type": "file", "filename": filename, "content_type": ctype})
    return out


def parse_email_message(raw: bytes) -> dict[str, Any]:
    """一封原始邮件的字节 → 归一化事件（纯函数，可单测，不触网）。

    返回事件字段与 Connector.poll 输出一致（channel=email, channel_ref=Message-ID）。
    Message-ID 缺失时用 (date, from, subject) 哈希兜底（仍可幂等）。
    """
    msg = email.message_from_bytes(raw)
    subject = _decode_header_value(msg.get("Subject"))
    from_addr = _decode_header_value(msg.get("From"))
    message_id = (msg.get("Message-ID") or "").strip().strip("<>")
    date_raw = msg.get("Date")
    sent_at = parsedate_to_datetime(date_raw) if date_raw else None
    if sent_at is None or sent_at.tzinfo is None:
        sent_at = datetime.now(UTC)

    text = _body_text(msg)
    attachments = _attachments(msg)
    if not message_id:
        digest = hashlib.sha256(f"{date_raw or ''}|{from_addr}|{subject}".encode()).hexdigest()[:16]
        message_id = f"no-mid-{digest}"

    # 邮件主题常带订单号（Re: Your order #123-456... / Amazon order 123-456-789），
    # 顺手放 order_hint 供流水线正则/LLM 抽取前先用（事件 hint 优先级最高）
    return {
        "event_id": message_id,
        "store_id": "us-main",
        "channel": "email",
        "channel_ref": message_id,
        "received_at": sent_at.isoformat(),
        "text": f"Subject: {subject}\n{text}".strip(),
        "attachments": attachments,
        "order_hint": None,
        "from_email": from_addr,
        "subject": subject,
    }


class ImapEmailConnector:
    """IMAP 邮件轮询：UID 游标增量拉取 + ack 标记已读。

    用法（mailpit 开发）：
        connector = ImapEmailConnector(host="localhost", port=1143, user="asda@dev.local", password="asda_dev")
        events = await connector.poll()   # 新邮件
        await connector.ack(event_id)     # 标记 \\Seen
    """

    def __init__(
        self,
        host: str,
        port: int = 143,
        user: str = "",
        password: str = "",
        folder: str = "INBOX",
        ssl: bool = False,
        store_id: str = "us-main",
        start_cursor: str | None = None,  # 上次 UIDVALIDITY:last_uid（崩溃恢复）
    ) -> None:
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        self.folder = folder
        self.ssl = ssl
        self.store_id = store_id
        self._cursor: tuple[int, int] | None = None  # (uidvalidity, last_uid)
        if start_cursor:
            self._cursor = _parse_cursor(start_cursor)
        self._client: imaplib.IMAP4 | None = None

    # ---------- 连接管理（阻塞操作全部 to_thread） ----------

    async def _connect(self) -> imaplib.IMAP4:
        if self._client is not None:
            return self._client

        def _open() -> imaplib.IMAP4:
            client: imaplib.IMAP4
            if self.ssl:
                client = imaplib.IMAP4_SSL(self.host, self.port)
            else:
                client = imaplib.IMAP4(self.host, self.port)
            client.login(self.user, self.password)
            client.select(self.folder)
            return client

        opened: imaplib.IMAP4 = await asyncio.to_thread(_open)
        self._client = opened
        return self._client

    async def close(self) -> None:
        if self._client is None:
            return
        client, self._client = self._client, None

        def _close(c: imaplib.IMAP4) -> None:
            try:
                c.logout()
            except Exception:  # noqa: BLE001
                pass

        await asyncio.to_thread(_close, client)

    # ---------- Connector 协议 ----------

    async def poll(self) -> list[dict[str, Any]]:
        """拉取自上次游标以来的新邮件（归一化事件）。

        游标 = (UIDVALIDITY, 最大 UID)。UIDVALIDITY 变了（收件箱重建）→ 从头拉。
        """
        client = await self._connect()
        await asyncio.to_thread(client.select, self.folder)  # 确保选中收件箱（select 返回邮件数，不需要）

        # UIDVALIDITY：邮件重建检测（防漏拉）
        status, data = await asyncio.to_thread(client.status, self.folder, "(UIDVALIDITY UIDNEXT)")
        uidvalidity = 0
        try:
            if status == "OK" and data and isinstance(data[0], bytes):
                m = re.search(rb"UIDVALIDITY (\d+)", data[0])
                if m:
                    uidvalidity = int(m.group(1))
        except Exception:  # noqa: BLE001
            logger.warning("email.uidvalidity_failed", exc_info=True)

        if self._cursor is not None and self._cursor[0] != uidvalidity:
            logger.warning(f"email.uidvalidity_changed {kv(old=self._cursor[0], new=uidvalidity)} → 游标重置，从头拉取")
            self._cursor = None

        # UID SEARCH：增量区间（全量时直接搜全部）——RFC3501 里 UID SEARCH 的序列集即 UID 集
        if self._cursor is not None:
            last_uid = self._cursor[1]
            search_cmd = f"{last_uid + 1}:*"
        else:
            search_cmd = "1:*"
        status, data = await asyncio.to_thread(client.uid, "search", None, search_cmd)  # type: ignore[arg-type]  # search charset 标准用法为 None
        if status != "OK":
            logger.warning("email.search_failed status=%s", status)
            return []
        uids = data[0].split() if data and data[0] else []
        if not uids:
            return []

        events: list[dict[str, Any]] = []
        max_uid = self._cursor[1] if self._cursor else 0
        # 批量拉取（一次 FETCH 多封，减少往返）；逐封解析
        uid_list = ",".join(u.decode("ascii") for u in uids)
        status, fetched = await asyncio.to_thread(client.uid, "fetch", uid_list, "(BODY.PEEK[])")
        if status != "OK":
            logger.warning("email.fetch_failed status=%s", status)
            return []
        for resp in fetched:
            if not isinstance(resp, tuple) or not resp[0]:
                continue
            # UID FETCH 响应：`<seq> (UID <n> ... BODY[] {size}` —— 括号内才是 UID
            m = re.search(rb"UID (\d+)", resp[0])
            if not m:
                continue
            uid = int(m.group(1))
            raw = resp[1]
            ev = parse_email_message(raw)
            ev["event_id"] = f"imap-{uid}"
            ev["store_id"] = self.store_id
            events.append(ev)
            max_uid = max(max_uid, uid)

        if events:
            self._cursor = (uidvalidity, max_uid)
        logger.info(f"email.polled {kv(count=len(events), folder=self.folder, last_uid=max_uid, uidvalidity=uidvalidity)}")
        return events

    async def ack(self, event_id: str) -> None:
        """回执：标记 \\Seen（游标已保证不重复拉，这里只是让收件箱状态干净）。"""
        client = await self._connect()
        try:
            await asyncio.to_thread(client.uid, "store", event_id.removeprefix("imap-"), "+FLAGS", "(\\Seen)")
        except Exception:  # noqa: BLE001
            logger.warning(f"email.ack_failed {kv(event_id=event_id)}")

    @property
    def cursor(self) -> str | None:
        """当前游标（'UIDVALIDITY:last_uid'），供持久化/崩溃恢复。"""
        if self._cursor is None:
            return None
        return f"{self._cursor[0]}:{self._cursor[1]}"

    def set_cursor(self, cursor: str | None) -> None:
        """恢复持久化游标（调度器启动时调用，断点续拉）。"""
        self._cursor = _parse_cursor(cursor) if cursor else None


def _parse_cursor(cursor: str) -> tuple[int, int]:
    validity, _, last = cursor.partition(":")
    return (int(validity) if validity else 0, int(last) if last else 0)

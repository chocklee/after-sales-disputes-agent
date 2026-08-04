"""IMAP 邮件 Connector 单测：原始邮件字节 → 归一化事件（纯函数，不触网）。

网络部分（poll/ack 走 mailpit）由集成场景覆盖，这里只测解析与游标逻辑。
"""

from __future__ import annotations

from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import format_datetime

from asda_connectors.email import ImapEmailConnector, _parse_cursor, parse_email_message


def _raw_email(subject: str = "Where is my order?", body: str = "Hello, I never received my package.",
               from_addr: str = "buyer@example.com", message_id: str = "<abc123@example.com>",
               html: bool = False) -> bytes:
    msg = EmailMessage()
    msg["Subject"] = subject  # EmailMessage 序列化时自动 RFC2047 编码非 ASCII 主题
    msg["From"] = from_addr
    msg["Message-ID"] = message_id
    msg["Date"] = format_datetime(datetime(2025, 6, 1, 10, 30, tzinfo=UTC))
    if html:
        msg.set_content("<html><body><p>Hello, I never received my package.</p></body></html>",
                        subtype="html")
    else:
        msg.set_content(body)
    return msg.as_bytes()


def test_parse_plain_text_email():
    ev = parse_email_message(_raw_email())
    assert ev["channel"] == "email"
    assert ev["channel_ref"] == "abc123@example.com"
    assert ev["event_id"] == "abc123@example.com"
    assert ev["from_email"] == "buyer@example.com"
    assert "Subject: Where is my order?" in ev["text"]
    assert "never received" in ev["text"]
    assert ev["attachments"] == []
    assert ev["received_at"].startswith("2025-06-01")


def test_parse_rfc2047_subject_and_html_body():
    """RFC2047 编码主题 + 纯 HTML 正文（去标签保留文本）。"""
    ev = parse_email_message(_raw_email(subject="我的订单到了吗", html=True))
    assert "我的订单到了吗" in ev["text"]
    assert "<html>" not in ev["text"]
    assert "never received" in ev["text"]


def test_parse_attachments_and_missing_message_id():
    msg = EmailMessage()
    msg["Subject"] = "broken item photo"
    msg["From"] = "buyer@example.com"
    msg.set_content("See attached photo of the damage.")
    msg.add_attachment(b"\x89PNG\r\n\x1a\n", maintype="image", subtype="png", filename="crack.png")
    raw = msg.as_bytes()
    ev = parse_email_message(raw)
    assert ev["attachments"] == [{"type": "image", "filename": "crack.png", "content_type": "image/png"}]
    assert ev["channel_ref"].startswith("no-mid-")  # 无 Message-ID → hash 兜底（仍可幂等）


def test_cursor_roundtrip():
    """游标持久化格式 'UIDVALIDITY:last_uid' 可解析回整数（崩溃恢复）。"""
    conn = ImapEmailConnector(host="h", port=143, user="u", password="p", start_cursor="12345:99")
    assert conn.cursor == "12345:99"
    conn.set_cursor("67890:7")
    assert conn.cursor == "67890:7"
    conn.set_cursor(None)
    assert conn.cursor is None
    assert _parse_cursor("42:100") == (42, 100)

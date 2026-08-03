"""
把 data/fixtures/messages.json 中 email 渠道的消息通过 SMTP 注入 Mailpit，
供 email-imap connector 通过 IMAP 轮询真实拉取（含附件下载）。

为什么不走 Mailpit HTTP API：不同版本对 POST /api/v1/messages 的接受格式
（raw RFC822 / multipart）不一致；SMTP(1025) 是 Mailpit 的标准注入方式，
且链路最真实：SMTP 进 → IMAP 出，与真实邮箱行为一致。

用法：
    docker compose up -d mailpit
    python infra/mock/seed_mail.py

依赖：Python 3.10+ 标准库（smtplib/email），无需第三方包。
附件：本地生成占位文件（纯色 PNG / 最小 PDF），真实测试时替换为真实照片/发票。
"""

from __future__ import annotations

import json
import smtplib
import struct
import sys
import zlib
from email.message import EmailMessage
from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[2] / "data" / "fixtures"
IMAGES = FIXTURES / "images"

SMTP_HOST = "localhost"
SMTP_PORT = 1025
TO_ADDRESS = "support@example.com"


def make_placeholder_png(path: Path, rgb: tuple[int, int, int] = (180, 200, 220), size: tuple[int, int] = (640, 480)) -> None:
    """零依赖生成纯色占位 PNG（真实测试时用真实商品照片替换）"""
    w, h = size

    def chunk(tag: bytes, data: bytes) -> bytes:
        c = tag + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c))

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)  # 8-bit RGB
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )
    path.write_bytes(png)


def make_placeholder_pdf(path: Path) -> None:
    """最小占位 PDF（内容文本，非完整排版；OCR 测试够用）"""
    body = (
        b"%%PDF-1.4\n"
        b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]"
        b"/Contents 4 0 R>>endobj\n"
        b"4 0 obj<</Length 60>>stream\n"
        b"BT /F1 12 Tf 72 720 Td (Invoice #113-9988776-5432109) Tj ET\n"
        b"endstream endobj\n"
        b"xref\n0 5\ntrailer<</Root 1 0 R/Size 5>>\nstartxref\n0\n%%EOF\n"
    )
    path.write_bytes(body)


def build_email(m: dict) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = f"buyer_{m['message_id']}@example-customer.com"
    msg["To"] = TO_ADDRESS
    msg["Subject"] = m["text"].strip().split("\n")[0][:80]
    msg["Date"] = m["sent_at"]
    msg.set_content(m["text"])

    for i, att in enumerate(m.get("attachments", [])):
        if att.get("type") == "pdf":
            p = IMAGES / f"{m['message_id']}_{i}.pdf"
            make_placeholder_pdf(p)
            msg.add_attachment(p.read_bytes(), maintype="application", subtype="pdf", filename=p.name)
        else:
            p = IMAGES / f"{m['message_id']}_{i}.png"
            make_placeholder_png(p)
            msg.add_attachment(p.read_bytes(), maintype="image", subtype="png", filename=p.name)
    return msg


def seed() -> int:
    messages = json.loads((FIXTURES / "messages.json").read_text(encoding="utf-8"))
    emails = [m for m in messages if m.get("channel") == "email"]
    if not emails:
        print("messages.json 中没有 channel=email 的消息，无事可做")
        return 0

    IMAGES.mkdir(parents=True, exist_ok=True)

    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as smtp:
            for m in emails:
                msg = build_email(m)
                smtp.send_message(msg)
                print(f"injected {m['message_id']} ({len(m.get('attachments', []))} attachment(s))")
    except ConnectionRefusedError as e:
        print(f"FAIL: 无法连接 Mailpit SMTP {SMTP_HOST}:{SMTP_PORT}（{e}）")
        print("提示：docker compose up -d mailpit")
        return 0
    except OSError as e:
        print(f"FAIL: 附件生成/读取失败（{e}）")
        return 0
    return len(emails)


if __name__ == "__main__":
    sys.exit(0 if seed() else 1)

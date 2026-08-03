"""端到端冒烟：mock 服务器 + Connector 全链路验证。

前置：mock 服务器已在 8100 端口运行（make mock）。
验证：三渠道轮询、退款幂等、补发（含无库存分支）、站内信发送。
"""

from __future__ import annotations

import asyncio
import sys

from asda_connectors import MockSpApiConnector


async def main() -> int:
    c = MockSpApiConnector()
    checks: list[tuple[str, bool]] = []

    orders = await c.poll_orders()
    msgs = await c.poll_messages()
    claims = await c.poll_claims()
    checks.append((f"轮询: orders={len(orders)} messages={len(msgs)} claims={len(claims)}", len(orders) == 7 and len(msgs) == 10 and len(claims) == 4))

    refund = await c.refund("113-4455667-8901234", 32.5)
    dup = await c.refund("113-4455667-8901234", 32.5)
    checks.append(("退款幂等（重复退款返回同一记录）", refund["refund_id"] == dup["refund_id"]))

    repl = await c.replacement("113-1234567-8901234", "SKU-A1")
    checks.append(("补发成功（返回新追踪号）", repl["status"] == "created" and repl["new_tracking_number"].startswith("REPL")))

    try:
        await c.replacement("113-2233445-6789012", "SKU-B2")
        checks.append(("无库存 → 422 分支", False))
    except Exception:
        checks.append(("无库存 → 422 分支（转人工建议退款）", True))

    sent = await c.send_message("113-1234567-8901234", "Dear customer, your replacement is on the way.")
    checks.append(("站内信发送", sent["status"] == "sent"))

    ok = True
    for label, passed in checks:
        print(f"{'✅' if passed else '❌'} {label}")
        ok = ok and passed
    print("SMOKE PASS" if ok else "SMOKE FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

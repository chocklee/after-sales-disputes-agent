"""Mock Connector：对接 infra/mock/mock_server.py，接口形状与真实 SP-API 对齐。

真实环境切换：用实现同一 Connector 协议的 SP-API connector 替换，下游零改动。
"""

from __future__ import annotations

from typing import Any

import httpx
from asda_core.config import PROJECT_ROOT, Settings


class MockSpApiConnector:
    """轮询订单/站内信/A-to-Z 索赔 + 执行退款/补发/发信（全部走 mock_server）。"""

    def __init__(self, base_url: str | None = None, store_id: str = "us-main") -> None:
        self.base_url = (base_url or Settings().mock_base_url).rstrip("/")
        self.store_id = store_id

    # ---------- 轮询（入站） ----------

    async def poll_orders(self, updated_after: str | None = None) -> list[dict[str, Any]]:
        params = {"updated_after": updated_after} if updated_after else None
        async with httpx.AsyncClient() as client:
            resp = await client.get(f"{self.base_url}/orders", params=params, timeout=10)
            resp.raise_for_status()
        return self._normalize_orders(resp.json().get("orders", []))

    async def poll_messages(self, updated_after: str | None = None) -> list[dict[str, Any]]:
        params = {"updated_after": updated_after} if updated_after else None
        async with httpx.AsyncClient() as client:
            resp = await client.get(f"{self.base_url}/messages", params=params, timeout=10)
            resp.raise_for_status()
        return resp.json().get("messages", [])

    async def poll_claims(self) -> list[dict[str, Any]]:
        async with httpx.AsyncClient() as client:
            resp = await client.get(f"{self.base_url}/claims", timeout=10)
            resp.raise_for_status()
        return resp.json().get("claims", [])

    async def poll_returns(self, updated_after: str | None = None) -> list[dict[str, Any]]:
        """FBA 退货申请轮询（SP-API Returns）：return_reason_code 即判定主要证据。"""
        params = {"updated_after": updated_after} if updated_after else None
        async with httpx.AsyncClient() as client:
            resp = await client.get(f"{self.base_url}/returns", params=params, timeout=10)
            resp.raise_for_status()
        return resp.json().get("returns", [])

    # ---------- 证据收集（流水线调用） ----------

    async def get_order(self, order_number: str) -> dict[str, Any] | None:
        """订单快照；查无返回 None（流水线 → 转人工，禁止猜测）。"""
        async with httpx.AsyncClient() as client:
            resp = await client.get(f"{self.base_url}/orders/{order_number}", timeout=10)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return self._normalize_orders([resp.json()])[0]

    async def get_tracking_by_order(self, order_number: str) -> dict[str, Any] | None:
        """按订单号查物流轨迹；无轨迹返回 None（FBA/无单号）。"""
        async with httpx.AsyncClient() as client:
            resp = await client.get(f"{self.base_url}/tracking/by-order/{order_number}", timeout=10)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return resp.json()

    async def get_buyer_history(self, customer_id: str) -> dict[str, Any] | None:
        """按买家标识查询近 90 天 / 7 天售后与差评画像（供 G2 闸门使用）。"""
        async with httpx.AsyncClient() as client:
            resp = await client.get(f"{self.base_url}/buyers/{customer_id}", timeout=10)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return resp.json()

    async def get_attachment(self, uri: str) -> bytes | None:
        """下载附件字节：s3://mock-bucket/<path> → data/fixtures/<path>（真实环境从对象存储读）。

        查无（文件缺失/非 fixtures 前缀）返回 None —— 图片分析降级，不阻塞流水线。
        """
        if not uri.startswith("s3://mock-bucket/"):
            return None
        rel = uri.removeprefix("s3://mock-bucket/")
        fixtures_root = (PROJECT_ROOT / "data" / "fixtures").resolve()
        path = (fixtures_root / rel).resolve()
        if not path.is_relative_to(fixtures_root):  # 防路径穿越
            return None
        try:
            return path.read_bytes()
        except OSError:
            return None

    # ---------- 执行（出站动作） ----------

    async def refund(self, order_id: str, amount: float, *, idempotency_key: str | None = None) -> dict[str, Any]:
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                f"{self.base_url}/refunds",
                json={"order_id": order_id, "amount": amount},
                headers=headers,
                timeout=10,
            )
            resp.raise_for_status()
        return resp.json()

    async def replacement(
        self,
        order_id: str,
        sku: str,
        quantity: int = 1,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """无库存时 mock 返回 422 → 调用方捕获后转人工建议退款。"""
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                f"{self.base_url}/replacement",
                json={"order_id": order_id, "sku": sku, "quantity": quantity},
                headers=headers,
                timeout=10,
            )
            resp.raise_for_status()
        return resp.json()

    async def send_message(
        self,
        order_id: str,
        body: str,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                f"{self.base_url}/messaging",
                json={"order_id": order_id, "body": body},
                headers=headers,
                timeout=10,
            )
            resp.raise_for_status()
        return resp.json()

    async def send_email(
        self,
        to: str,
        subject: str,
        body: str,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """发送邮件（mock 记录；生产走邮件服务/Mailpit）。"""
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                f"{self.base_url}/emails",
                json={"to": to, "subject": subject, "body": body},
                headers=headers,
                timeout=10,
            )
            resp.raise_for_status()
        return resp.json()

    async def submit_a2z_defense(
        self,
        claim_id: str,
        content: str,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """提交 A2Z 索赔辩护函（mock_server /a2z/defense）。"""
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                f"{self.base_url}/a2z/defense",
                json={"claim_id": claim_id, "content": content},
                headers=headers,
                timeout=10,
            )
            resp.raise_for_status()
        return resp.json()

    # ---------- 归一化 ----------

    @staticmethod
    def _normalize_orders(orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """把 mock/SP-API 订单响应归一化为订单快照（判定用快照，防后续变更污染）。"""
        normalized = []
        for o in orders:
            normalized.append(
                {
                    "order_number": o["order_number"],
                    "marketplace": o.get("marketplace", "amazon_us"),
                    "fulfillment_channel": o.get("fulfillment_channel", "FBM"),
                    "purchased_at": o.get("purchased_at"),
                    "amount_total": o.get("amount_total"),
                    "currency": o.get("currency", "USD"),
                    "customer_id": o.get("customer_id"),
                    "items": o.get("items", []),
                    "status": o.get("status"),
                }
            )
        return normalized

    async def ack(self, event_id: str) -> None:
        """mock：游标推进由 poll 的 updated_after 天然实现，无额外 ack。"""
        return None

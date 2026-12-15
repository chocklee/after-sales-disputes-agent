"""生产外部渠道适配器：Amazon SP-API（LWA OAuth + 429 退避 + 幂等键）、承运商追踪 API 与 S3/OSS 附件读取。"""

from __future__ import annotations

import importlib
import time
from pathlib import Path
from typing import Any

import httpx
from asda_core.logging import get_logger, kv

logger = get_logger("asda.connectors.prod")


class AmazonSpApiConnector:
    """Amazon SP-API 生产适配器（LWA OAuth 自动续期、指数退避限流、Idempotency-Key 透传）。"""

    def __init__(
        self,
        *,
        endpoint: str = "https://sellingpartnerapi-na.amazon.com",
        lwa_endpoint: str = "https://api.amazon.com/auth/o2/token",
        client_id: str,
        client_secret: str,
        refresh_token: str,
        marketplace_id: str = "ATVPDKIKX0DER",
        max_retries: int = 3,
        retry_base_s: float = 0.2,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.lwa_endpoint = lwa_endpoint
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self.marketplace_id = marketplace_id
        self.max_retries = max(1, int(max_retries))
        self.retry_base_s = max(0.0, float(retry_base_s))
        self._client = client
        self._access_token: str = ""
        self._token_expires_at: float = 0.0

    async def _get_access_token(self) -> str:
        now = time.monotonic()
        if self._access_token and now < self._token_expires_at - 60.0:
            return self._access_token

        data = {
            "grant_type": "refresh_token",
            "refresh_token": self.refresh_token,
            "client_id": self.client_id,
            "client_secret": self.client_secret,
        }
        if self._client is not None:
            resp = await self._client.post(self.lwa_endpoint, data=data, timeout=15)
        else:
            async with httpx.AsyncClient() as c:
                resp = await c.post(self.lwa_endpoint, data=data, timeout=15)
        resp.raise_for_status()
        body = resp.json()
        self._access_token = str(body["access_token"])
        expires_in = float(body.get("expires_in", 3600))
        self._token_expires_at = time.monotonic() + expires_in
        return self._access_token

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> httpx.Response:
        url = f"{self.endpoint}{path}"
        last_exc: Exception | None = None

        for attempt in range(1, self.max_retries + 1):
            token = await self._get_access_token()
            headers: dict[str, str] = {
                "x-amz-access-token": token,
                "accept": "application/json",
            }
            if idempotency_key:
                headers["Idempotency-Key"] = idempotency_key

            if self._client is not None:
                resp = await self._client.request(method, url, json=json_body, headers=headers, timeout=15)
            else:
                async with httpx.AsyncClient() as c:
                    resp = await c.request(method, url, json=json_body, headers=headers, timeout=15)

            if resp.status_code in (429, 503) and attempt < self.max_retries:
                retry_after = float(resp.headers.get("Retry-After") or (self.retry_base_s * (2 ** (attempt - 1))))
                logger.warning(f"sp_api.throttled {kv(path=path, status=resp.status_code, retry_after=retry_after)}")
                if retry_after > 0:
                    import asyncio

                    await asyncio.sleep(retry_after)
                continue

            if resp.status_code == 401 and attempt < self.max_retries:
                self._access_token = ""
                continue

            try:
                resp.raise_for_status()
                return resp
            except httpx.HTTPStatusError as e:
                last_exc = e
                break

        if last_exc is not None:
            raise last_exc
        raise RuntimeError(f"SP-API request exhausted retries: {path}")

    async def get_order(self, order_number: str) -> dict[str, Any] | None:
        try:
            resp = await self._request("GET", f"/orders/v0/orders/{order_number}")
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            raise
        payload = resp.json().get("payload") or resp.json()
        return {
            "order_number": payload.get("AmazonOrderId", order_number),
            "marketplace": self.marketplace_id,
            "fulfillment_channel": payload.get("FulfillmentChannel", "FBM"),
            "purchased_at": payload.get("PurchaseDate"),
            "amount_total": float((payload.get("OrderTotal") or {}).get("Amount") or 0.0),
            "currency": (payload.get("OrderTotal") or {}).get("CurrencyCode", "USD"),
            "customer_id": (payload.get("BuyerInfo") or {}).get("BuyerEmail"),
            "items": payload.get("OrderItems", []),
            "status": payload.get("OrderStatus"),
        }

    async def refund(self, order_id: str, amount: float, *, idempotency_key: str | None = None) -> dict[str, Any]:
        resp = await self._request(
            "POST",
            f"/finances/v0/orders/{order_id}/refunds",
            json_body={"order_id": order_id, "amount": amount},
            idempotency_key=idempotency_key,
        )
        return dict(resp.json())

    async def replacement(
        self,
        order_id: str,
        sku: str,
        quantity: int = 1,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        resp = await self._request(
            "POST",
            "/fba/outbound/2020-07-01/fulfillmentOrders",
            json_body={"order_id": order_id, "sku": sku, "quantity": quantity},
            idempotency_key=idempotency_key,
        )
        return dict(resp.json())

    async def send_message(self, order_id: str, body: str, *, idempotency_key: str | None = None) -> dict[str, Any]:
        resp = await self._request(
            "POST",
            f"/messaging/v1/orders/{order_id}/messages",
            json_body={"text": body, "marketplaceIds": [self.marketplace_id]},
            idempotency_key=idempotency_key,
        )
        return dict(resp.json())

    async def submit_a2z_defense(
        self,
        claim_id: str,
        content: str,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        resp = await self._request(
            "POST",
            f"/claims/v1/a2z/{claim_id}/defense",
            json_body={"claim_id": claim_id, "content": content},
            idempotency_key=idempotency_key,
        )
        return dict(resp.json())


class CarrierTrackingConnector:
    """生产承运商物流追踪 REST 适配器（支持 API Key 鉴权与 429/503 重试）。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str = "",
        max_retries: int = 3,
        retry_base_s: float = 0.2,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.max_retries = max(1, int(max_retries))
        self.retry_base_s = max(0.0, float(retry_base_s))
        self._client = client

    async def get_tracking_by_order(self, order_number: str) -> dict[str, Any] | None:
        url = f"{self.base_url}/trackings/{order_number}"
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

        for attempt in range(1, self.max_retries + 1):
            if self._client is not None:
                resp = await self._client.get(url, headers=headers, timeout=10)
            else:
                async with httpx.AsyncClient() as c:
                    resp = await c.get(url, headers=headers, timeout=10)
            if resp.status_code == 404:
                return None
            if resp.status_code in (429, 503) and attempt < self.max_retries:
                if self.retry_base_s > 0:
                    import asyncio

                    await asyncio.sleep(self.retry_base_s * (2 ** (attempt - 1)))
                continue
            resp.raise_for_status()
            data = resp.json()
            return {
                "order_number": order_number,
                "carrier": data.get("carrier", "unknown"),
                "tracking_number": data.get("tracking_number", ""),
                "status": data.get("status", ""),
                "events": list(data.get("events") or []),
            }
        return None


class S3AttachmentStore:
    """S3 / OSS 买家破损附件安全读取器（防路径穿越 + 体积上限控制）。"""

    def __init__(
        self,
        bucket: str,
        *,
        endpoint_url: str | None = None,
        region: str = "us-east-1",
        max_bytes: int = 10 * 1024 * 1024,
        s3_client: Any | None = None,
    ) -> None:
        self.bucket = bucket
        self.endpoint_url = endpoint_url
        self.region = region
        self.max_bytes = max(1, int(max_bytes))
        self._s3_client = s3_client

    def _client(self) -> Any:
        if self._s3_client is None:
            boto3 = importlib.import_module("boto3")
            self._s3_client = boto3.client(
                "s3",
                endpoint_url=self.endpoint_url or None,
                region_name=self.region,
            )
        return self._s3_client

    def _parse_uri(self, uri: str) -> tuple[str, str] | None:
        if uri.startswith("s3://"):
            without = uri[len("s3://") :]
            parts = without.split("/", 1)
            if len(parts) != 2 or not parts[0] or not parts[1]:
                return None
            bucket, key = parts[0], parts[1]
        else:
            bucket, key = self.bucket, uri.lstrip("/")
        if not key or ".." in Path(key).parts or key.startswith("/"):
            return None
        return bucket, key

    async def get_attachment(self, uri: str) -> bytes | None:
        parsed = self._parse_uri(uri)
        if parsed is None:
            return None
        bucket, key = parsed
        try:
            obj = self._client().get_object(Bucket=bucket, Key=key)
            raw = obj["Body"].read()
            if not isinstance(raw, (bytes, bytearray)) or len(raw) > self.max_bytes:
                return None
            return bytes(raw)
        except Exception as e:  # noqa: BLE001 — 附件降级不阻塞裁决流水线
            logger.warning(f"s3.attachment_failed {kv(bucket=bucket, key=key, error=type(e).__name__)}")
            return None

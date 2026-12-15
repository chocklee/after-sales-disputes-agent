"""
Mock 服务器：模拟 SP-API 与物流聚合 API 的关键端点。

用途：在拿到亚马逊卖家/开发者账号之前，用 data/fixtures/ 下的合成数据
开发、测试整条流水线。接口形状对齐真实 SP-API 的关键字段，connector
从 mock 切到真实实现时只改配置不改代码。

启动：
    uvicorn mock_server:app --port 8100
依赖：fastapi, uvicorn（随工程骨架 pyproject.toml 安装）

注意：这是开发/测试专用 mock，不实现真实鉴权与限流；POST 端点均幂等。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

FIXTURES = Path(__file__).resolve().parents[2] / "data" / "fixtures"

app = FastAPI(title="Mock SP-API + Logistics")


def _load(name: str) -> list[dict[str, Any]]:
    with (FIXTURES / name).open(encoding="utf-8") as f:
        return json.load(f)


# ---------- fixtures 时间保鲜 ----------
# fixtures 是静态日期（2025-06），若系统时间已远，未妥投轨迹会被误判为"停滞 7 天"。
# 加载时把所有 ISO 时间戳整体平移到最近（保持相对间隔），使判定不受日期过期影响。

_TIME_KEYS = {"purchased_at", "occurred_at", "sent_at", "filed_at", "response_deadline", "created_at"}


def _all_ts(obj: Any, out: list[datetime]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in _TIME_KEYS and isinstance(v, str):
                try:
                    out.append(datetime.fromisoformat(v.replace("Z", "+00:00")))
                except ValueError:
                    pass
            else:
                _all_ts(v, out)
    elif isinstance(obj, list):
        for x in obj:
            _all_ts(x, out)


def _shift_timestamps(data: Any) -> None:
    stamps: list[datetime] = []
    _all_ts(data, stamps)
    if not stamps:
        return
    delta = datetime.now(UTC) - max(stamps)
    if delta.total_seconds() < 3600:
        return  # 已足够新

    def shift(obj: Any) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k in _TIME_KEYS and isinstance(v, str):
                    try:
                        obj[k] = (datetime.fromisoformat(v.replace("Z", "+00:00")) + delta).isoformat()
                    except ValueError:
                        pass
                else:
                    shift(v)
        elif isinstance(obj, list):
            for x in obj:
                shift(x)

    shift(data)


ORDERS: list[dict[str, Any]] = _load("orders.json")
_shift_timestamps(ORDERS)
SHIPMENTS: list[dict[str, Any]] = _load("shipments.json")
_shift_timestamps(SHIPMENTS)
MESSAGES: list[dict[str, Any]] = _load("messages.json")
_shift_timestamps(MESSAGES)

# 幂等模拟：已执行的退款/已发送消息（内存，重启即清空，真实实现落库）
_REFUNDS: dict[str, dict[str, Any]] = {}
_SENT_MESSAGES: dict[str, dict[str, Any]] = {}
_SENT_EMAILS: dict[str, dict[str, Any]] = {}


# ---------- Orders（对齐 SP-API Orders 关键字段） ----------

@app.get("/orders")
def list_orders(updated_after: str | None = None) -> dict[str, Any]:
    """connector 轮询订单增量：?updated_after=ISO8601"""
    orders = ORDERS
    if updated_after:
        cutoff = datetime.fromisoformat(updated_after.replace("Z", "+00:00"))
        orders = [
            o for o in ORDERS
            if datetime.fromisoformat(o["purchased_at"].replace("Z", "+00:00")) >= cutoff
        ]
    return {"orders": orders}


@app.get("/orders/{order_number}")
def get_order(order_number: str) -> dict[str, Any]:
    for o in ORDERS:
        if o["order_number"] == order_number:
            return o
    raise HTTPException(status_code=404, detail="Order not found")


# ---------- 物流轨迹（对齐 AfterShip/17TRACK 归一化事件） ----------

@app.get("/tracking/{tracking_number}")
def get_tracking(tracking_number: str) -> dict[str, Any]:
    for s in SHIPMENTS:
        if s["tracking_number"] == tracking_number:
            return s
    raise HTTPException(status_code=404, detail="Tracking not found")


@app.get("/tracking/by-order/{order_number}")
def get_tracking_by_order(order_number: str) -> dict[str, Any]:
    """按订单号查轨迹（connector 证据收集用）"""
    for s in SHIPMENTS:
        if s["order_number"] == order_number:
            return s
    raise HTTPException(status_code=404, detail="Tracking not found for order")


# ---------- 站内信（对齐 SP-API Messaging） ----------

@app.get("/messages")
def list_messages(updated_after: str | None = None) -> dict[str, Any]:
    msgs = MESSAGES
    if updated_after:
        cutoff = datetime.fromisoformat(updated_after.replace("Z", "+00:00"))
        msgs = [
            m for m in MESSAGES
            if datetime.fromisoformat(m["sent_at"].replace("Z", "+00:00")) >= cutoff
        ]
    return {"messages": msgs}


class SendMessageRequest(BaseModel):
    order_id: str
    body: str


@app.post("/messaging")
def send_message(req: SendMessageRequest) -> dict[str, Any]:
    """幂等模拟发送站内信（真实实现：SP-API Messaging + 模板合规校验）"""
    key = f"{req.order_id}:{req.body}"
    if key in _SENT_MESSAGES:
        return _SENT_MESSAGES[key]
    record = {"message_id": f"out_{len(_SENT_MESSAGES) + 1}", "status": "sent", "at": datetime.now(UTC).isoformat()}
    _SENT_MESSAGES[key] = record
    return record


class EmailRequest(BaseModel):
    to: str
    subject: str
    body: str


@app.post("/emails")
def send_email(req: EmailRequest) -> dict[str, Any]:
    """模拟发送邮件（自动回复买家；生产走邮件服务/Mailpit）"""
    key = f"{req.to}:{req.subject}"
    if key in _SENT_EMAILS:
        return _SENT_EMAILS[key]
    record = {"email_id": f"em_{len(_SENT_EMAILS) + 1}", "to": req.to, "subject": req.subject, "status": "sent",
              "at": datetime.now(UTC).isoformat()}
    _SENT_EMAILS[key] = record
    return record


# ---------- 退款（对齐 SP-API Refunds） ----------

class RefundRequest(BaseModel):
    order_id: str
    amount: float
    reason: str = "AFTER_SALE"


@app.post("/refunds")
def create_refund(req: RefundRequest) -> dict[str, Any]:
    """幂等模拟退款：同一订单重复退款返回已存在记录"""
    key = f"{req.order_id}:{req.amount}"
    if key in _REFUNDS:
        return _REFUNDS[key]
    order = get_order(req.order_id)
    if req.amount > order["amount_total"]:
        raise HTTPException(status_code=422, detail="Refund exceeds order total")
    record = {"refund_id": f"rf_{len(_REFUNDS) + 1}", "order_id": req.order_id, "amount": req.amount, "status": "success"}
    _REFUNDS[key] = record
    return record


# ---------- 退货申请（对齐 SP-API Returns） ----------

RETURNS: list[dict[str, Any]] = _load("returns.json")
_shift_timestamps(RETURNS)


@app.get("/returns")
def list_returns(updated_after: str | None = None) -> dict[str, Any]:
    """FBA 路径：退货原因码即判定主要证据（fixtures 时间保鲜同上）"""
    returns = RETURNS
    if updated_after:
        cutoff = datetime.fromisoformat(updated_after.replace("Z", "+00:00"))
        returns = [
            r for r in RETURNS
            if datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) >= cutoff
        ]
    return {"returns": returns}


# ---------- A-to-Z 索赔（时限扫描/辩护函/高优先级队列测试用） ----------

CLAIMS: list[dict[str, Any]] = _load("claims.json")
_shift_timestamps(CLAIMS)


@app.get("/claims")
def list_claims() -> dict[str, Any]:
    """connector 轮询 A-to-Z 索赔；response_deadline 供时限扫描器计算剩余时间"""
    return {"claims": CLAIMS}


_BUYER_PROFILES: dict[str, dict[str, Any]] = {
    "cust_risky_01": {
        "customer_id": "cust_risky_01",
        "a2z_count_90d": 3,
        "refund_rate_90d": 0.42,
        "cases_7d": 3,
        "bad_review_flag": True,
    },
    "cust_normal_01": {
        "customer_id": "cust_normal_01",
        "a2z_count_90d": 0,
        "refund_rate_90d": 0.05,
        "cases_7d": 0,
        "bad_review_flag": False,
    },
}


@app.get("/buyers/{customer_id}")
def get_buyer_history(customer_id: str) -> dict[str, Any]:
    """模拟买家历史画像查询，供 G2 防薅羊毛闸门使用。"""
    if customer_id in _BUYER_PROFILES:
        return _BUYER_PROFILES[customer_id]
    return {
        "customer_id": customer_id,
        "a2z_count_90d": 0,
        "refund_rate_90d": 0.0,
        "cases_7d": 0,
        "bad_review_flag": False,
    }


class DefenseRequest(BaseModel):
    claim_id: str
    content: str


@app.post("/a2z/defense")
def submit_defense(req: DefenseRequest) -> dict[str, Any]:
    """模拟提交辩护（真实实现：见文档 H1 卡点——无官方 API，走证据包+人工/第三方）"""
    for c in CLAIMS:
        if c["claim_id"] == req.claim_id:
            return {"defense_id": f"def_{req.claim_id}", "claim_id": req.claim_id, "status": "submitted"}
    raise HTTPException(status_code=404, detail="Claim not found")


# ---------- 库存与补发（执行器依赖） ----------

# 内置库存表：SKU-B2 无库存 → 触发"无库存转人工建议退款"分支
_INVENTORY: dict[str, int] = {"SKU-A1": 50, "SKU-B2": 0, "SKU-C3": 3, "SKU-D4": 120, "SKU-E5": 0, "SKU-F6": 80, "SKU-G7": 15}


@app.get("/inventory/{sku}")
def check_inventory(sku: str) -> dict[str, Any]:
    available = _INVENTORY.get(sku, 0) > 0
    return {"sku": sku, "available": available, "qty": _INVENTORY.get(sku, 0)}


class ReplacementRequest(BaseModel):
    order_id: str
    sku: str
    quantity: int = 1


@app.post("/replacement")
def create_replacement(req: ReplacementRequest) -> dict[str, Any]:
    """幂等模拟创建补发单；无库存返回 422（执行器捕获后转人工）"""
    if _INVENTORY.get(req.sku, 0) < req.quantity:
        raise HTTPException(status_code=422, detail=f"Insufficient stock for {req.sku}")
    return {
        "replacement_id": f"rp_{req.order_id}_{req.sku}",
        "order_id": req.order_id,
        "sku": req.sku,
        "new_tracking_number": f"REPL{len(_REFUNDS) + 1001}",
        "status": "created",
    }

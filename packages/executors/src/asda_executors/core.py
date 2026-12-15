"""动作执行器（IMPLEMENTATION.md §6.6）。

统一语义：
- 幂等：idempotency_key = case_id:action_type:params 指纹——重复执行返回已存在记录，不重复调用渠道
- 落库：actions 表（pending → success/failed），actor 区分 agent/human
- 重试：最多 max_attempts 次（指数退避），耗尽后 failed + error → 上游转人工
- 通知：退款/补发/拒绝/调查后发送模板通知（TemplateStore）

仓库可替换：PgActionRepository（生产）/ MemoryActionRepository（测试/演示）。
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID, uuid4

from asda_core.logging import get_logger, kv
from asda_core.metrics import metrics
from asda_core.templates import TemplateStore


class ActionRepo(Protocol):
    async def get_by_key(self, idempotency_key: str) -> dict[str, Any] | None: ...

    async def create_pending(
        self, *, case_id: UUID, action_type: str, idempotency_key: str,
        actor: str = "agent", amount: float | None = None,
        currency: str | None = None, payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...

    async def mark(
        self, action_id: UUID, *, status: str, error: str | None = None,
        payload: dict[str, Any] | None = None, attempt_count: int | None = None,
    ) -> dict[str, Any]: ...


class MemoryActionRepository:
    """内存版动作仓库（无 DB 的测试/演示用），接口与 PgActionRepository 一致。"""

    def __init__(self) -> None:
        self._by_key: dict[str, dict[str, Any]] = {}

    async def get_by_key(self, idempotency_key: str) -> dict[str, Any] | None:
        return self._by_key.get(idempotency_key)

    async def create_pending(self, **kwargs: Any) -> dict[str, Any]:
        row = {
            "id": uuid4(),
            "status": "pending",
            "attempt_count": 0,
            "error": None,
            "completed_at": None,
            "created_at": None,
            **kwargs,
        }
        self._by_key[kwargs["idempotency_key"]] = row
        return dict(row)

    async def mark(self, action_id: UUID, **kwargs: Any) -> dict[str, Any]:
        for row in self._by_key.values():
            if row["id"] == action_id:
                row.update(kwargs)
                return dict(row)
        raise KeyError(f"action {action_id} not found")

    async def sum_daily_refunds(self) -> float:
        return sum(
            float(row.get("amount") or 0.0)
            for row in self._by_key.values()
            if row.get("action_type") in ("refund", "partial_refund") and row.get("status") in ("pending", "success")
        )


@dataclass
class ActionResult:
    action_id: UUID
    action_type: str
    status: str  # success | failed | duplicate
    payload: dict[str, Any] | None = None
    error: str | None = None
    attempt_count: int = 0
    duplicate: bool = False
    record: dict[str, Any] = field(default_factory=dict)


async def _invoke_port(fn: Any, *args: Any, idempotency_key: str, **kwargs: Any) -> Any:
    """调用下游渠道端口；若其签名接收 idempotency_key 或 **kwargs 则透传幂等键。"""
    try:
        sig = inspect.signature(fn)
        accepts_key = "idempotency_key" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
    except (TypeError, ValueError):
        accepts_key = False
    if accepts_key:
        return await fn(*args, idempotency_key=idempotency_key, **kwargs)
    return await fn(*args, **kwargs)


def idempotency_key(case_id: UUID, action_type: str, params: dict[str, Any]) -> str:
    """幂等键：case_id + action_type + 参数指纹（排序序列化保证稳定）。"""
    fingerprint = hashlib.sha256(
        json.dumps(params, sort_keys=True, default=str).encode()
    ).hexdigest()[:16]
    return f"{case_id}:{action_type}:{fingerprint}"


logger = get_logger("asda.executor")


class Executor:
    """统一动作执行入口（agent 流水线 / 人工复核共用）。"""

    def __init__(
        self,
        ports: Any,
        action_repo: ActionRepo,
        templates: TemplateStore | None = None,
        max_attempts: int = 3,
        retry_base_seconds: float = 0.1,
    ) -> None:
        self.ports = ports
        self.repo = action_repo
        self.templates = templates
        self.max_attempts = max_attempts
        self.retry_base = retry_base_seconds

    async def execute(
        self,
        case: Any,
        action_type: str,
        *,
        params: dict[str, Any] | None = None,
        actor: str = "agent",
    ) -> ActionResult:
        """执行动作（幂等 + 重试 + 落库）。params 含动作参数（order_number/amount/sku 等）。"""
        params = params or {}
        key = idempotency_key(case.id, action_type, params)

        existing = await self.repo.get_by_key(key)
        if existing is not None:
            # 幂等命中：不重复执行（并发/重放防护）
            logger.info(f"action.idempotent {kv(case_id=case.id, action=action_type, status=existing.get('status'))}")
            return ActionResult(
                action_id=existing["id"],
                action_type=action_type,
                status=existing["status"] if existing["status"] == "success" else "duplicate",
                payload=existing.get("payload"),
                error=existing.get("error"),
                attempt_count=existing.get("attempt_count", 0),
                duplicate=True,
                record=existing,
            )

        record = await self.repo.create_pending(
            case_id=case.id,
            action_type=action_type,
            idempotency_key=key,
            actor=actor,
            amount=params.get("amount"),
            currency=params.get("currency"),
            payload=params,
        )

        last_error: str | None = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                result = await self._dispatch(case, action_type, params, key=key)
                await self.repo.mark(
                    record["id"], status="success", payload=result, attempt_count=attempt
                )
                metrics.inc_action(action_type, "success")
                logger.info(f"action.succeeded {kv(case_id=case.id, action=action_type, attempts=attempt, action_id=str(record['id']))}")
                return ActionResult(
                    action_id=record["id"], action_type=action_type, status="success",
                    payload=result, attempt_count=attempt, record=record,
                )
            except Exception as e:  # noqa: BLE001 —— 渠道失败统一走重试/转人工
                last_error = f"{type(e).__name__}: {e}"
                logger.warning(f"action.retry {kv(case_id=case.id, action=action_type, attempt=attempt, error=last_error)}")
                if attempt < self.max_attempts:
                    await asyncio.sleep(self.retry_base * (2 ** (attempt - 1)))

        await self.repo.mark(record["id"], status="failed", error=last_error, attempt_count=self.max_attempts)
        metrics.inc_action(action_type, "failed")
        logger.error(f"action.failed {kv(case_id=case.id, action=action_type, attempts=self.max_attempts, error=last_error)}")
        return ActionResult(
            action_id=record["id"], action_type=action_type, status="failed",
            error=last_error, attempt_count=self.max_attempts, record=record,
        )

    # ---------- 内部 ----------

    async def _dispatch(self, case: Any, action_type: str, params: dict[str, Any], *, key: str = "") -> dict[str, Any]:
        """执行渠道动作 + 模板通知（将幂等键透传至支持的下游渠道接口）。"""
        order_number = str(params.get("order_number") or case.order_number or "")
        if not order_number:
            raise ValueError("no order_number for action dispatch")

        if action_type in ("refund", "partial_refund"):
            amount = float(params.get("amount") or 0.0)
            if amount <= 0:
                raise ValueError(f"{action_type} requires amount > 0")
            result = await _invoke_port(self.ports.refund, order_number, amount, idempotency_key=key)
            await self._notify(order_number, "refund", idempotency_key=f"{key}:notify" if key else "")
            out: dict[str, Any] = {
                "refund_id": result.get("refund_id"),
                "amount": amount,
                "order_number": order_number,
            }
            if action_type == "partial_refund":
                out["partial"] = True
            return out

        if action_type == "a2z_defense":
            claim_id = str(params.get("claim_id") or case.channel_ref or "")
            content = str(params.get("content") or "").strip()
            if not claim_id or not content:
                raise ValueError("a2z_defense requires claim_id and content")
            result = await _invoke_port(self.ports.submit_a2z_defense, claim_id, content, idempotency_key=key)
            return {
                "defense_id": result.get("defense_id"),
                "claim_id": claim_id,
                "status": result.get("status", "submitted"),
                "order_number": order_number,
            }

        if action_type == "replacement":
            sku = params.get("sku") or ""
            if not sku:
                raise ValueError("replacement requires sku")
            result = await _invoke_port(self.ports.replacement, order_number, sku, idempotency_key=key)
            tracking = result.get("new_tracking_number", "")
            await self._notify(order_number, "replacement", tracking_number=tracking, idempotency_key=f"{key}:notify" if key else "")
            return {
                "replacement_id": result.get("replacement_id"),
                "tracking_number": tracking,
                "order_number": order_number,
            }

        if action_type == "reject":
            await self._notify(order_number, "reject", idempotency_key=f"{key}:notify" if key else "")
            return {"order_number": order_number}

        if action_type == "investigate":
            await self._notify(order_number, "investigate", idempotency_key=f"{key}:notify" if key else "")
            return {"order_number": order_number}

        raise ValueError(f"unknown action_type: {action_type}")

    async def _notify(self, order_number: str, template: str, *, idempotency_key: str = "", **variables: str) -> None:
        if self.templates is None:
            return
        try:
            await _invoke_port(
                self.ports.send_message,
                order_number,
                self.templates.render(template, order_number=order_number, **variables),
                idempotency_key=idempotency_key,
            )
        except Exception:  # noqa: BLE001 —— 通知失败不阻断主动作（已成功），审计由 actions 记录
            pass

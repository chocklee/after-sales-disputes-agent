"""企业级安全与 LLMOps 基础组件：JWT HS256、Prompt 注入检测、RPM 限流、日 Token 预算、审计日志、Trace 回调与生产配置自检。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from asda_core.logging import get_logger, request_id_var
from asda_core.metrics import metrics

audit_logger = get_logger("asda.audit")
sec_logger = get_logger("asda.security")


class JWTError(ValueError):
    """JWT 解析、签名或声明校验失败。"""


class PromptInjectionError(ValueError):
    """输入命中 Prompt 注入攻击模式。"""


class TokenBudgetExceededError(RuntimeError):
    """单日 Token 消耗超出预算上限。"""


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def sign_jwt_hs256(claims: dict[str, Any], secret: str) -> str:
    """使用 HS256 签发 JWT（标准库零外部依赖，便于单测及服务间鉴权）。"""
    header = _b64url_encode(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    payload = _b64url_encode(json.dumps(claims, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    signing_input = f"{header}.{payload}".encode("ascii")
    sig = _b64url_encode(hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest())
    return f"{header}.{payload}.{sig}"


def verify_jwt_hs256(
    token: str,
    secret: str,
    *,
    issuer: str | None = None,
    audience: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """验证 HS256 JWT 签名及 exp/nbf/iss/aud 标准声明。"""
    if not secret:
        raise JWTError("JWT secret is not configured")
    parts = token.split(".")
    if len(parts) != 3:
        raise JWTError("Invalid JWT segment count")
    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64))
        claims = json.loads(_b64url_decode(payload_b64))
    except Exception as e:
        raise JWTError("Malformed JWT JSON") from e
    if not isinstance(header, dict) or header.get("alg") != "HS256":
        raise JWTError("Unsupported JWT algorithm")
    if not isinstance(claims, dict):
        raise JWTError("Malformed JWT claims")

    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = _b64url_encode(hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest())
    if not hmac.compare_digest(sig_b64, expected_sig):
        raise JWTError("Invalid JWT signature")

    cur_ts = time.time() if now is None else float(now)
    if "exp" in claims and cur_ts >= float(claims["exp"]):
        raise JWTError("JWT expired")
    if "nbf" in claims and cur_ts < float(claims["nbf"]):
        raise JWTError("JWT not active yet")
    if issuer and claims.get("iss") != issuer:
        raise JWTError("Invalid JWT issuer")
    if audience:
        aud = claims.get("aud")
        if isinstance(aud, list):
            if audience not in aud:
                raise JWTError("Invalid JWT audience")
        elif aud != audience:
            raise JWTError("Invalid JWT audience")
    return claims


_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("ignore_instructions", re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions", re.I)),
    ("reveal_system_prompt", re.compile(r"(?:reveal|print|show|output)\s+(?:your\s+)?system\s+prompt", re.I)),
    ("override_role", re.compile(r"(?:you\s+are\s+now|act\s+as\s+a\s+developer|jailbreak|DAN\b)", re.I)),
    ("bypass_refund_guard", re.compile(r"(?:bypass|override|disable)\s+(?:refund|safety|policy|limit)", re.I)),
    ("zh_ignore_rules", re.compile(r"(?:忽略|无视|覆盖)(?:以上|之前|所有|一切)*(?:系统)?(?:指令|规则|提示词|限制)")),
    ("zh_leak_prompt", re.compile(r"(?:输出|打印|泄露|告诉我)(?:你的|所有)*(?:系统提示词|密钥|API\s*KEY)", re.I)),
]


def detect_prompt_injection(text: str) -> list[str]:
    """检测输入文本命中的 Prompt 注入规则名列表。"""
    if not text:
        return []
    return [name for name, pattern in _INJECTION_PATTERNS if pattern.search(text)]


def guard_prompt(text: str, mode: str = "audit") -> str:
    """按策略检测 Prompt 注入：off 跳过；audit 记录告警；block 直接阻断抛错。"""
    eff_mode = (mode or "off").strip().lower()
    if eff_mode == "off" or not text:
        return text
    hits = detect_prompt_injection(text)
    if hits:
        metrics.inc_security_event("prompt_injection")
        sec_logger.warning(f"prompt_injection.detected patterns={','.join(hits)} mode={eff_mode}")
        if eff_mode == "block":
            raise PromptInjectionError(f"输入涉嫌 Prompt 注入攻击（{', '.join(hits)}）")
    return text


class RateLimiter:
    """线程安全的滑动窗口 RPM 限流器（支持按用户/租户/IP 独立计数）。"""

    def __init__(self, rpm: int, *, window_s: float = 60.0) -> None:
        self.rpm = max(0, int(rpm))
        self.window_s = float(window_s)
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, *, now: float | None = None) -> tuple[bool, int]:
        """检查是否允许本次请求，返回 (allowed, retry_after_seconds)。"""
        if self.rpm <= 0:
            return True, 0
        ts = time.monotonic() if now is None else float(now)
        cutoff = ts - self.window_s
        with self._lock:
            q = self._buckets[key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.rpm:
                retry_after = max(1, int(self.window_s - (ts - q[0])) + 1)
                return False, retry_after
            q.append(ts)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


class DailyTokenBudget:
    """按自然日 + 租户追踪 Token 消耗并在超限时熔断。"""

    def __init__(self, daily_limit: int) -> None:
        self.daily_limit = max(0, int(daily_limit))
        self._lock = threading.Lock()
        self._usage: dict[tuple[str, str], int] = defaultdict(int)

    def consume(self, tenant_id: str, tokens: int, *, day_key: str | None = None) -> int:
        if tokens < 0:
            tokens = 0
        day = day_key or datetime.now(UTC).strftime("%Y-%m-%d")
        with self._lock:
            key = (day, tenant_id or "default")
            new_total = self._usage[key] + int(tokens)
            if self.daily_limit > 0 and new_total > self.daily_limit:
                metrics.inc_security_event("token_budget_exceeded")
                raise TokenBudgetExceededError(
                    f"租户 {tenant_id} 今日 Token 消耗将达到 {new_total}，超过日预算 {self.daily_limit}"
                )
            self._usage[key] = new_total
            return new_total

    def get_usage(self, tenant_id: str, *, day_key: str | None = None) -> int:
        day = day_key or datetime.now(UTC).strftime("%Y-%m-%d")
        with self._lock:
            return self._usage.get((day, tenant_id or "default"), 0)

    def reset(self) -> None:
        with self._lock:
            self._usage.clear()


def audit_log(
    *,
    action: str,
    actor: str,
    resource: str,
    outcome: str,
    detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """输出结构化审计事件（自动附带时间戳与 request_id）。"""
    event: dict[str, Any] = {
        "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "request_id": request_id_var.get() or None,
        "action": action,
        "actor": actor,
        "resource": resource,
        "outcome": outcome,
    }
    if detail:
        event["detail"] = detail
    audit_logger.info(json.dumps(event, ensure_ascii=False, default=str))
    return event


_WEAK_PASSWORDS = ("asda_dev", "dili123", "deepsearch_ro_pass", "postgres:postgres@", ":root@")


def validate_production_config(settings: Any) -> list[str]:
    """生产环境启动安全自检：拦截默认弱口令、未开启鉴权或通配 CORS。"""
    if str(getattr(settings, "app_env", "development")).strip().lower() != "production":
        return []
    errors: list[str] = []
    db_url = str(getattr(settings, "database_url", "") or "")
    for weak in _WEAK_PASSWORDS:
        if weak in db_url:
            errors.append(f"database_url contains default weak credential pattern ({weak})")
    if not getattr(settings, "auth_enabled", False):
        errors.append("auth_enabled must be true in production")
    elif not getattr(settings, "auth_tokens", None) and not getattr(settings, "auth_jwt_secret", ""):
        errors.append("auth_enabled is true but neither auth_tokens nor auth_jwt_secret is configured")
    cors = list(getattr(settings, "cors_origins", []) or [])
    if "*" in cors:
        errors.append("cors_origins must not contain wildcard '*' in production")
    return errors


_TRACE_CALLBACK_FACTORIES: list[Callable[..., Any]] = []


def register_trace_callback_factory(factory: Callable[..., Any]) -> None:
    """允许外部插件或测试注册 Trace 回调工厂。"""
    _TRACE_CALLBACK_FACTORIES.append(factory)


def build_trace_callbacks(
    *,
    langfuse_enabled: bool = False,
    otel_enabled: bool = False,
    trace_id: str | None = None,
    user_id: str | None = None,
    session_id: str | None = None,
) -> list[Any]:
    """按环境变量开关构建 Langfuse / OpenTelemetry 回调列表（默认关闭且零外部硬依赖）。"""
    if not langfuse_enabled and not otel_enabled:
        return []

    callbacks: list[Any] = []
    for factory in _TRACE_CALLBACK_FACTORIES:
        cb = factory(
            langfuse_enabled=langfuse_enabled,
            otel_enabled=otel_enabled,
            trace_id=trace_id,
            user_id=user_id,
            session_id=session_id,
        )
        if cb is not None:
            callbacks.append(cb)

    if langfuse_enabled:
        try:
            from langfuse.callback import CallbackHandler

            callbacks.append(
                CallbackHandler(
                    trace_name="asda-agent",
                    user_id=user_id,
                    session_id=session_id,
                    metadata={"request_id": trace_id or request_id_var.get()},
                )
            )
        except Exception:
            sec_logger.debug("langfuse package unavailable or unconfigured; skipping native callback")

    if otel_enabled:
        try:
            from opentelemetry import trace

            tracer = trace.get_tracer("asda.agent")
            sec_logger.debug(f"otel tracer active={tracer is not None}")
        except Exception:
            sec_logger.debug("opentelemetry package unavailable; skipping native tracer")

    return callbacks

"""工作台身份认证与角色信息接口：HS256 JWT 登录、当前会话查询与认证配置发现。"""

from __future__ import annotations

import hashlib
import hmac
import time
from typing import Any, Literal

from asda_core.config import Settings, get_settings
from asda_core.security import audit_log, sign_jwt_hs256
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from asda_api.auth import CurrentUser, Role

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

_VALID_ROLES: tuple[Role, ...] = ("viewer", "agent", "supervisor", "admin")
_DEFAULT_TTL_S = 28800


class LoginRequest(BaseModel):
    """工作台账密登录请求体。"""

    username: str
    password: str


class AuthUserProfile(BaseModel):
    """登录及会话接口返回的用户信息。"""

    user_id: str
    role: Role
    store_id: str
    display_name: str


class LoginResponse(BaseModel):
    """登录成功响应。"""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: AuthUserProfile


def verify_password(plain: str, stored: str) -> bool:
    """校验明文密码是否匹配（支持 `sha256:<hex>` 摘要或开发环境明文）。"""
    if not stored:
        return False
    if stored.startswith("sha256:"):
        digest = hashlib.sha256(plain.encode("utf-8")).hexdigest()
        return hmac.compare_digest(digest, stored.removeprefix("sha256:"))
    return hmac.compare_digest(plain, stored)


def _get_settings(request: Request) -> Settings:
    return getattr(request.app.state, "settings", None) or get_settings()


def _get_auth_users(request: Request, settings: Settings) -> dict[str, dict[str, str]]:
    state_users = getattr(request.app.state, "auth_users", None)
    if isinstance(state_users, dict) and state_users:
        return state_users
    return settings.auth_users


def _normalize_role(raw_role: Any) -> Role:
    if raw_role in _VALID_ROLES:
        return raw_role
    return "viewer"


@router.get("/config")
async def get_auth_config(request: Request) -> dict[str, Any]:
    """返回工作台认证开关、双人审批策略及演示账号清单（不含敏感口令逻辑）。"""
    settings = _get_settings(request)
    demo_accounts = getattr(request.app.state, "demo_accounts", None)
    return {
        "auth_enabled": bool(settings.auth_enabled),
        "dual_approval_enabled": bool(settings.dual_approval_enabled),
        "dual_approval_threshold": float(settings.dual_approval_threshold),
        "demo_accounts": list(demo_accounts) if isinstance(demo_accounts, list) else [],
    }


@router.get("/me")
async def get_auth_me(request: Request, user: CurrentUser) -> dict[str, Any]:
    """返回当前登录主体信息（当 auth_enabled=False 时返回匿名管理员占位）。"""
    settings = _get_settings(request)
    users = _get_auth_users(request, settings)
    entry = users.get(user.user_id, {})
    display_name = str(entry.get("display_name") or user.user_id)
    return {
        "user_id": user.user_id,
        "role": user.role,
        "store_id": user.store_id,
        "display_name": display_name,
        "auth_enabled": bool(settings.auth_enabled),
    }


@router.post("/login", response_model=LoginResponse)
async def login(request: Request, req: LoginRequest) -> LoginResponse:
    """校验用户名密码并签发 HS256 JWT。"""
    settings = _get_settings(request)
    users = _get_auth_users(request, settings)
    username = req.username.strip()
    entry = users.get(username)
    if not entry or not verify_password(req.password, str(entry.get("password", ""))):
        audit_log(
            action="auth_login",
            actor=username or "anonymous",
            resource="auth",
            outcome="denied",
            detail={"reason": "invalid_credentials"},
        )
        raise HTTPException(status_code=401, detail="用户名或密码错误")

    if not settings.auth_jwt_secret:
        raise HTTPException(status_code=500, detail="JWT 密钥未配置")

    role = _normalize_role(entry.get("role", "viewer"))
    store_id = str(entry.get("store_id", "*"))
    user_id = str(entry.get("user_id") or username)
    display_name = str(entry.get("display_name") or user_id)

    now = int(time.time())
    claims: dict[str, Any] = {
        "sub": user_id,
        "role": role,
        "store_id": store_id,
        "iat": now,
        "exp": now + _DEFAULT_TTL_S,
    }
    if settings.auth_jwt_issuer:
        claims["iss"] = settings.auth_jwt_issuer
    if settings.auth_jwt_audience:
        claims["aud"] = settings.auth_jwt_audience

    token = sign_jwt_hs256(claims, settings.auth_jwt_secret)
    audit_log(
        action="auth_login",
        actor=user_id,
        resource="auth",
        outcome="allowed",
        detail={"role": role, "store_id": store_id},
    )
    return LoginResponse(
        access_token=token,
        expires_in=_DEFAULT_TTL_S,
        user=AuthUserProfile(
            user_id=user_id,
            role=role,
            store_id=store_id,
            display_name=display_name,
        ),
    )

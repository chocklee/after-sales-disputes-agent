"""API 鉴权、RBAC 角色校验与多店铺隔离。

当 `settings.auth_enabled=False`（默认开发/测试模式）时放行请求并赋予 `admin` 身份；
开启后要求 `Authorization: Bearer <token>` 并按 `settings.auth_tokens` 解析用户角色与店铺范围。
"""

from __future__ import annotations

import hmac
from collections.abc import Callable, Coroutine
from typing import Annotated, Any, Literal

from asda_core.security import JWTError, verify_jwt_hs256
from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel

Role = Literal["viewer", "agent", "supervisor", "admin"]


class AuthUser(BaseModel):
    """已认证的操作员上下文。"""

    user_id: str
    role: Role = "viewer"
    store_id: str = "*"


def _match_token(token: str, token_map: dict[str, dict[str, str]]) -> dict[str, str] | None:
    for candidate, info in token_map.items():
        if hmac.compare_digest(token, candidate):
            return info
    return None


async def get_current_user(request: Request) -> AuthUser:
    """FastAPI 依赖：提取当前操作员。未启用 auth 时返回匿名管理员。"""
    settings = getattr(request.app.state, "settings", None)
    if settings is None or not getattr(settings, "auth_enabled", False):
        return AuthUser(user_id="anonymous", role="admin", store_id="*")

    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail="缺少 Bearer Token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = auth_header[len("Bearer ") :].strip()
    if not token:
        raise HTTPException(
            status_code=401,
            detail="Bearer Token 为空",
            headers={"WWW-Authenticate": "Bearer"},
        )

    entry = _match_token(token, getattr(settings, "auth_tokens", {}) or {})
    if entry is None:
        jwt_secret = getattr(settings, "auth_jwt_secret", "") or ""
        if jwt_secret:
            try:
                claims = verify_jwt_hs256(
                    token,
                    jwt_secret,
                    issuer=getattr(settings, "auth_jwt_issuer", "") or None,
                    audience=getattr(settings, "auth_jwt_audience", "") or None,
                )
                entry = {
                    "user_id": str(claims.get("sub") or claims.get("user_id") or "jwt_user"),
                    "role": str(claims.get("role", "viewer")),
                    "store_id": str(claims.get("store_id", "*")),
                }
            except JWTError:
                entry = None
    if entry is None:
        raise HTTPException(
            status_code=401,
            detail="无效的认证 Token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    raw_role = entry.get("role", "viewer")
    role: Role = raw_role if raw_role in ("viewer", "agent", "supervisor", "admin") else "viewer"  # type: ignore[assignment]
    return AuthUser(
        user_id=entry.get("user_id", "user"),
        role=role,
        store_id=entry.get("store_id", "*"),
    )


def require_roles(*roles: Role) -> Callable[..., Coroutine[Any, Any, AuthUser]]:
    """FastAPI 依赖工厂：校验当前用户角色是否在允许列表中。"""

    async def _check(user: Annotated[AuthUser, Depends(get_current_user)]) -> AuthUser:
        if user.role not in roles:
            raise HTTPException(
                status_code=403,
                detail=f"权限不足：需要角色 {', '.join(roles)}，当前为 {user.role}",
            )
        return user

    return _check


CurrentUser = Annotated[AuthUser, Depends(get_current_user)]
OperatorUser = Annotated[AuthUser, Depends(require_roles("agent", "supervisor", "admin"))]


def enforce_store_access(user: AuthUser, store_id: str) -> None:
    """校验用户是否有权访问指定店铺（`store_id='*'` 表示跨店管理员）。"""
    if user.store_id != "*" and store_id and user.store_id != store_id:
        raise HTTPException(status_code=403, detail=f"无权访问店铺 {store_id} 的数据")

"""A1 鉴权接口 handler（薄封装：只调 ``app.state.ops.auth``，不做权限判断）。

- ``POST /auth/login``：成功写 HttpOnly Cookie 并返回 ``MeResponse``；
- ``POST /auth/logout``：吊销会话并清 Cookie（204）；
- ``POST /auth/password``：自助改密（204，成功后吊销除当前会话外全部会话）；
- ``GET  /me``：角色 + 权限列表 + ``must_change_password``。

Cookie 属性（冻结）：``xinglin_sid``；``HttpOnly``；``SameSite=Lax``；
``Path=/api/v1``；``Secure=Settings.cookie_secure``。
"""

from __future__ import annotations

from typing import Any

from fastapi import Depends, Request, Response

from contexts.medical_qa.interfaces.errors import get_request_id
from contexts.ops_console.domain.models import Identity
from contexts.ops_console.interfaces.dependencies import (
    SESSION_COOKIE_NAME,
    require_authenticated,
)
from contexts.ops_console.interfaces.schemas import (
    LoginRequest,
    MeResponse,
    PasswordChangeRequest,
)

__all__ = ["change_password", "login", "logout", "me"]

#: Cookie 路径：只对 /api/v1/* 生效（不含 /health）
_COOKIE_PATH = "/api/v1"


def _ops(request: Request) -> Any:
    return request.app.state.ops


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _ua(request: Request) -> str | None:
    value = request.headers.get("user-agent")
    return value[:200] if value else None


def _cookie_kwargs(request: Request) -> dict[str, Any]:
    settings = getattr(request.app.state, "settings", None)
    return {
        "key": SESSION_COOKIE_NAME,
        "httponly": True,
        "samesite": "lax",
        "path": _COOKIE_PATH,
        "secure": bool(getattr(settings, "cookie_secure", False)),
    }


async def login(payload: LoginRequest, request: Request, response: Response) -> MeResponse:
    """登录：成功写会话 Cookie；失败由全局处理器映射为 401（统一文案）。"""
    result = _ops(request).auth.login(
        username=payload.username,
        password=payload.password,
        ip=_client_ip(request),
        ua=_ua(request),
        request_id=get_request_id(request),
    )
    response.set_cookie(value=result.cookie_value, **_cookie_kwargs(request))
    return MeResponse(**_ops(request).auth.me(result.identity))


async def logout(
    request: Request,
    response: Response,
    identity: Identity = Depends(require_authenticated()),
) -> Response:
    """登出：吊销会话 + 清 Cookie（204）。"""
    _ops(request).auth.logout(
        identity=identity,
        ip=_client_ip(request),
        ua=_ua(request),
        request_id=get_request_id(request),
    )
    response.delete_cookie(key=SESSION_COOKIE_NAME, path=_COOKIE_PATH)
    response.status_code = 204
    return response


async def change_password(
    payload: PasswordChangeRequest,
    request: Request,
    identity: Identity = Depends(require_authenticated()),
) -> Response:
    """自助改密（204）；成功后吊销除当前会话外全部会话。"""
    _ops(request).auth.change_password(
        identity=identity,
        current_password=payload.current_password,
        new_password=payload.new_password,
        ip=_client_ip(request),
        ua=_ua(request),
        request_id=get_request_id(request),
    )
    return Response(status_code=204)


async def me(request: Request, identity: Identity = Depends(require_authenticated())) -> MeResponse:
    """当前身份：角色 + 权限列表 + 是否必须改密。"""
    return MeResponse(**_ops(request).auth.me(identity))

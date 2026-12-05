"""ops_console 依赖解析（A1）。

- :func:`resolve_identity`：唯一身份入口（先 Cookie ``xinglin_sid``，后 Bearer ``xlk_``）；
  结果缓存在 ``request.state.identity``，中间件与路由依赖共用同一份；
- :func:`enforce_csrf`：Cookie 认证的非 GET 必须同源 Origin 或
  ``Sec-Fetch-Site: same-origin``，缺失 → 403；Bearer 不校验 Origin；
- :func:`require` / :func:`require_authenticated`：handler 的**唯一**权限入口，
  策略来自 ``domain.policy.ROLE_POLICY``（handler 不得自行判断角色）。
"""

from __future__ import annotations

from typing import Any, Callable

from fastapi import Depends, Request

from config.settings import Settings

from contexts.ops_console.domain.errors import AuthenticationRequired, PermissionDenied
from contexts.ops_console.domain.models import ANONYMOUS, Identity

__all__ = [
    "SESSION_COOKIE_NAME",
    "enforce_csrf",
    "require",
    "require_authenticated",
    "resolve_identity",
]

#: 会话 Cookie 名
SESSION_COOKIE_NAME = "xinglin_sid"

#: 这些方法不触发 CSRF 校验
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


def _ops(request: Request) -> Any:
    return getattr(request.app.state, "ops", None)


def _settings(request: Request) -> Settings | None:
    return getattr(request.app.state, "settings", None)


def resolve_identity(request: Request) -> Identity:
    """解析本次请求的身份；无 ops 上下文时降级为匿名。"""
    cached = getattr(request.state, "identity", None)
    if isinstance(cached, Identity):
        return cached
    ops = _ops(request)
    if ops is None:
        request.state.identity = ANONYMOUS
        return ANONYMOUS
    cookie_value = request.cookies.get(SESSION_COOKIE_NAME)
    bearer: str | None = None
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        bearer = header[7:].strip() or None
    identity = ops.auth.resolve(cookie_value=cookie_value, bearer=bearer)
    request.state.identity = identity
    return identity


def _expected_origin(request: Request) -> str:
    return str(request.base_url).rstrip("/")


def enforce_csrf(request: Request, identity: Identity) -> None:
    """Cookie 认证的非 GET 请求必须同源；Bearer 与匿名不校验。"""
    if identity.auth_method != "cookie":
        return
    if request.method.upper() in _SAFE_METHODS:
        return
    if (request.headers.get("sec-fetch-site") or "").lower() == "same-origin":
        return
    origin = request.headers.get("origin")
    if origin:
        if origin == _expected_origin(request):
            return
        settings = _settings(request)
        allowlist = settings.csrf_origin_allowlist if settings is not None else ()
        if origin in allowlist:
            return
    raise PermissionDenied("跨站请求被拒绝（CSRF 校验失败）。")


def require_authenticated() -> Callable[..., Identity]:
    """只要求「已认证」的依赖（``/me``、``/auth/password`` 等）。"""

    async def dependency(request: Request, identity: Identity = Depends(resolve_identity)) -> Identity:
        if not identity.is_authenticated:
            raise AuthenticationRequired("登录状态已失效，请重新登录后重试。")
        return identity

    return dependency


def require(resource: str, action: str) -> Callable[..., Identity]:
    """要求具体权限 ``resource:action`` 的依赖（handler 唯一权限入口）。"""
    permission = f"{resource}:{action}"

    async def dependency(identity: Identity = Depends(require_authenticated())) -> Identity:
        if permission not in identity.permissions:
            raise PermissionDenied(f"当前账号缺少权限：{permission}")
        return identity

    return dependency

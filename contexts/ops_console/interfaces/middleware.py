"""ops_console 中间件（A1）：身份解析 + CSRF + ``require_auth_for_ask`` 门控。

冻结约束：
- 挂载顺序（由 ``composition.mount_ops`` 保证）：``RequestId``（最外）→ ``Identity``
  → ``RateLimit``；A3 的 ``Maintenance`` 插在 ``Identity`` 之外（维护态优先于鉴权）；
- 只对 ``{api_prefix}/*`` 生效；``/health``、``{api_prefix}/health``、``{api_prefix}/meta``
  **不解析身份**（存活/依赖探针不得依赖运维库）；
- Cookie 认证的非 GET 缺同源 Origin → 403；Bearer 免 Origin；
- ``Settings.require_auth_for_ask=true`` 时，匿名 ``POST {api_prefix}/ask`` → 401
  （员工端阶段③开关，默认 false：匿名照旧可用）；
- 身份解析异常（运维库故障等）**降级为匿名**并只记异常类型名 ——
  员工端可用性不被运维库拖垮，而管理后台路由仍会 401（fail closed）。
"""

from __future__ import annotations

from typing import Any

from fastapi import Request

from config.logging_config import get_logger

from contexts.medical_qa.interfaces.errors import error_response
from contexts.medical_qa.interfaces.schemas import ErrorCode
from contexts.ops_console.domain.errors import OpsError
from contexts.ops_console.domain.models import ANONYMOUS, Identity
from contexts.ops_console.interfaces.dependencies import enforce_csrf, resolve_identity

logger = get_logger(__name__)

__all__ = ["ErrorCaptureMiddleware", "IdentityMiddleware", "MaintenanceMiddleware"]


class MaintenanceMiddleware:
    """维护态门禁（A3）：只拦 ``POST {api_prefix}/ask`` → 503 + Retry-After。

    必须挂在 ``RequestId`` **内侧**（否则 503 没有 ``request_id``）与 ``Identity`` 外侧
    （维护态优先于鉴权，且不查运维库）。
    """

    def __init__(self, app: Any, *, api_prefix: str = "/api/v1", retry_after: int = 60) -> None:
        self.app = app
        self._ask_path = f"{api_prefix.rstrip('/')}/ask"
        self._retry_after = int(retry_after)

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        if str(scope.get("method") or "").upper() != "POST" or str(scope.get("path") or "") != self._ask_path:
            await self.app(scope, receive, send)
            return
        ops = getattr(getattr(scope.get("app"), "state", None), "ops", None)
        maintenance = getattr(ops, "maintenance", None)
        if maintenance is None or not maintenance.active:
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive)
        response = error_response(ErrorCode.SERVICE_MAINTENANCE, request)
        response.headers["Retry-After"] = str(self._retry_after)
        await response(scope, receive, send)


#: 需要落错误流水的状态码
_CAPTURE_STATUSES = frozenset({429, 500, 502, 503, 504})


class ErrorCaptureMiddleware:
    """A5 错误流水采集：只记真异常（5xx/429/504），不读响应体、不落问题原文。"""

    def __init__(self, app: Any, *, api_prefix: str = "/api/v1") -> None:
        self.app = app
        self._prefix = api_prefix.rstrip("/")
        self._skip = frozenset({"/health", f"{self._prefix}/health", f"{self._prefix}/meta"})

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path") or "")
        if not path.startswith(self._prefix) or path in self._skip:
            await self.app(scope, receive, send)
            return
        status = {"value": 0}

        async def _send(message: dict) -> None:
            if message.get("type") == "http.response.start":
                status["value"] = int(message.get("status") or 0)
            await send(message)

        try:
            await self.app(scope, receive, _send)
        finally:
            if status["value"] in _CAPTURE_STATUSES:
                self._record(scope, status["value"])

    @staticmethod
    def _record(scope: dict, status: int) -> None:
        try:
            ops = getattr(getattr(scope.get("app"), "state", None), "ops", None)
            service = getattr(ops, "errors", None)
            if service is None:
                return
            request_id = str((scope.get("state") or {}).get("request_id") or "")
            if not request_id:
                return
            code = {
                429: "RATE_LIMITED",
                503: "SERVICE_MAINTENANCE",
                504: "GATEWAY_TIMEOUT",
            }.get(status, "INTERNAL_ERROR")
            kind = {429: "rate_limited", 504: "timeout", 503: "server_error"}.get(status, "server_error")
            service.record(
                request_id=request_id,
                http_status=status,
                code=code,
                kind=kind,
                elapsed_ms=None,
            )
        except Exception:
            # 采集是尽力而为：失败只影响可观测性，不影响响应
            return


class IdentityMiddleware:
    """纯 ASGI 中间件：解析身份 → CSRF → 员工端强制登录开关。"""

    def __init__(self, app: Any, *, api_prefix: str = "/api/v1") -> None:
        self.app = app
        self._api_prefix = api_prefix.rstrip("/")
        self._skip_paths = frozenset({"/health", f"{self._api_prefix}/health", f"{self._api_prefix}/meta"})
        self._ask_path = f"{self._api_prefix}/ask"

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path") or "")
        if not path.startswith(self._api_prefix) or path in self._skip_paths:
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive)
        identity: Identity = ANONYMOUS
        try:
            identity = resolve_identity(request)
            enforce_csrf(request, identity)
        except OpsError as exc:
            await self._reject(scope, receive, send, request, exc)
            return
        except Exception as exc:  # 运维库故障等：降级匿名，只记类型名
            logger.error("身份解析失败，降级为匿名: %s", type(exc).__name__)
            request.state.identity = ANONYMOUS
            identity = ANONYMOUS

        settings = getattr(request.app.state, "settings", None)
        if (
            settings is not None
            and bool(getattr(settings, "require_auth_for_ask", False))
            and str(scope.get("method") or "").upper() == "POST"
            and path == self._ask_path
            and not identity.is_authenticated
        ):
            response = error_response(ErrorCode.UNAUTHORIZED, request)
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)

    async def _reject(self, scope: dict, receive: Any, send: Any, request: Request, exc: OpsError) -> None:
        from contexts.ops_console.interfaces.errors import _code_for  # 局部导入避免循环

        code = _code_for(exc)
        logger.warning("运维中间件拒绝请求: %s", code.value)
        response = error_response(
            code, request, message=str(exc) if code != ErrorCode.INTERNAL_ERROR else None
        )
        await response(scope, receive, send)

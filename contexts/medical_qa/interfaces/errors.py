"""S6 接口层：全局异常映射、统一错误响应与链路追踪 ID。

对应 14.15「当接口处理失败时：不应向用户直接暴露内部错误；应返回明确的错误
状态；应尽可能提供用户能够理解的提示；正常请求不得因为其他用户请求失败而
受到影响」，以及 ACC-027 / ACC-030 / ACC-031、用户裁决（S6 边界 1）。

设计要点：
- 所有异常（含 RequestValidationError / HTTPException / InfrastructureError /
  任意未预期 Exception）都收敛为 :class:`ErrorResponse` 三字段统一体；
- 5xx 的 message 由 ``build_error`` 强制覆写为通用文案，且**不写回任何异常
  文本、堆栈、查询语句、模块名、密钥**；内部细节只以「异常类型名」进日志；
- ``request_id`` 贯穿日志与响应（含 ``X-Request-ID`` 头），便于排查而不泄露内部；
- 每个请求独立处理，故障隔离（14.15 最后一条）。

分层：依赖 ``fastapi`` / ``starlette``、``config`` 与 ``interfaces.schemas``；
``InfrastructureError`` 仅作为异常类型判断，不引入任何适配器实现。
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from config.logging_config import get_logger, reset_request_id, set_request_id

from contexts.medical_qa.infrastructure.errors import InfrastructureError
from contexts.medical_qa.interfaces.schemas import (
    ERROR_HTTP_STATUS,
    ErrorCode,
    ErrorResponse,
    build_error,
)

logger = get_logger(__name__)

__all__ = [
    "ApiError",
    "RequestIdMiddleware",
    "new_request_id",
    "get_request_id",
    "error_response",
    "register_exception_handlers",
    "REQUEST_ID_HEADER",
]

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def new_request_id() -> str:
    return uuid.uuid4().hex


def get_request_id(request: Request) -> str:
    """取本请求的 request_id；中间件未挂载时也能安全降级生成。"""
    value = getattr(request.state, "request_id", "")
    if isinstance(value, str) and _REQUEST_ID_RE.match(value):
        return value
    return new_request_id()


def _log_extra(request: Request) -> dict[str, str]:
    """日志 ``extra``：让异常日志显式携带 rid，与响应体/响应头保持同一值。"""
    rid = get_request_id(request)
    if getattr(request.state, "request_id", "") != rid:
        request.state.request_id = rid
    return {"request_id": rid}


class ApiError(Exception):
    """接口层主动抛出的可归因错误（如限流、非法查询）。"""

    def __init__(
        self,
        code: ErrorCode,
        *,
        message: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(code.value)
        self.code = code
        self.message = message
        self.headers = headers or {}


class RequestIdMiddleware:
    """纯 ASGI 中间件：为每个请求注入 request_id 并回写响应头。

    接受客户端传入的合法 ``X-Request-ID``（便于链路串联），非法值一律重新生成，
    避免响应头注入。中间件异常不会影响其他请求（14.15）。
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                   for k, v in scope.get("headers", [])}
        candidate = headers.get(REQUEST_ID_HEADER.lower(), "")
        rid = candidate if _REQUEST_ID_RE.match(candidate) else new_request_id()

        state = scope.setdefault("state", {})
        state["request_id"] = rid

        async def send_with_id(message: dict) -> None:
            if message["type"] == "http.response.start":
                raw = list(message.get("headers") or [])
                raw = [(k, v) for k, v in raw
                       if k.decode("latin-1").lower() != REQUEST_ID_HEADER.lower()]
                raw.append((REQUEST_ID_HEADER.lower().encode("latin-1"), rid.encode("latin-1")))
                message = {**message, "headers": raw}
            await send(message)

        token = set_request_id(rid)
        try:
            await self.app(scope, receive, send_with_id)
        finally:
            reset_request_id(token)


def error_response(
    code: ErrorCode,
    request: Request,
    *,
    message: str | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """所有错误路径的唯一出口：统一三字段错误体 + 语义化 HTTP 码。"""
    body: ErrorResponse = build_error(code, get_request_id(request), message=message)
    status = ERROR_HTTP_STATUS[code]
    return JSONResponse(
        status_code=status,
        content=body.model_dump(mode="json"),
        headers={**(headers or {}), REQUEST_ID_HEADER: body.request_id},
    )


def _status_to_code(status: int) -> ErrorCode:
    """Starlette HTTPException → 业务错误码（不回显框架 detail）。"""
    mapping: dict[int, ErrorCode] = {
        400: ErrorCode.INVALID_REQUEST,
        401: ErrorCode.UNAUTHORIZED,
        403: ErrorCode.FORBIDDEN,
        404: ErrorCode.NOT_FOUND,
        405: ErrorCode.METHOD_NOT_ALLOWED,
        408: ErrorCode.GATEWAY_TIMEOUT,
        409: ErrorCode.CONFLICT,
        429: ErrorCode.RATE_LIMITED,
        503: ErrorCode.SERVICE_UNAVAILABLE,
        504: ErrorCode.GATEWAY_TIMEOUT,
    }
    if status in mapping:
        return mapping[status]
    if 500 <= status < 600:
        return ErrorCode.INTERNAL_ERROR
    return ErrorCode.INVALID_REQUEST


def _validation_message(exc: RequestValidationError) -> str:
    """把 pydantic 校验错误翻译为用户能理解的提示，不回显输入值/内部模型信息。"""
    try:
        errors = exc.errors()
    except Exception:
        errors = []
    for err in errors:
        loc = [str(x) for x in (err.get("loc") or [])]
        etype = str(err.get("type") or "")
        if "question" in loc:
            if etype.startswith("string_too_long") or etype.startswith("too_long"):
                return "问题内容过长，请精简后重试。"
            if etype.startswith("value_error") or etype.startswith("string_too_short"):
                return "问题内容不能为空，请重新输入。"
            return "问题内容不合法，请检查后重试。"
    return "请求内容不合法，请检查后重试。"


def register_exception_handlers(app: FastAPI) -> None:
    """注册全局异常映射；任何异常都不得把内部细节带进响应体。"""

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        logger.warning("接口可归因错误: %s", exc.code.value, extra=_log_extra(request))
        return error_response(
            exc.code, request, message=exc.message, headers=exc.headers
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        logger.warning(
            "请求校验失败: %s", _validation_message(exc), extra=_log_extra(request)
        )
        return error_response(
            ErrorCode.INVALID_REQUEST, request, message=_validation_message(exc)
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _status_to_code(exc.status_code)
        logger.warning(
            "HTTP 异常映射: %s -> %s", exc.status_code, code.value, extra=_log_extra(request)
        )
        return error_response(code, request, headers=getattr(exc, "headers", None))

    @app.exception_handler(InfrastructureError)
    async def _infra_error(request: Request, exc: InfrastructureError) -> JSONResponse:
        # 只记异常类型，绝不回显 message（可能含连接串/查询语句）
        logger.error("依赖故障: %s", type(exc).__name__, extra=_log_extra(request))
        return error_response(ErrorCode.SERVICE_UNAVAILABLE, request)

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
        # FR-027 / ACC-031：内部异常只记类型，响应为通用 500 错误体
        logger.error("接口未预期异常: %s", type(exc).__name__, extra=_log_extra(request))
        return error_response(ErrorCode.INTERNAL_ERROR, request)

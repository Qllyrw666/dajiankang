"""ops_console 接口层错误映射（A1）。

把领域错误映射到共享契约 ``contexts.medical_qa.interfaces.schemas.ErrorCode``，
并统一走 ``contexts.medical_qa.interfaces.errors.error_response``
（三字段错误体 + ``X-Request-ID``；5xx 只给通用文案）。

===========================  ==========================
领域错误                     业务码 / HTTP
===========================  ==========================
``AuthenticationRequired``   ``UNAUTHORIZED`` / 401
``PermissionDenied``         ``FORBIDDEN`` / 403
``NotFoundError``            ``NOT_FOUND`` / 404
``ConflictError``            ``CONFLICT`` / 409
``ValidationError``          ``INVALID_REQUEST`` / 400
===========================  ==========================

约束：不返回堆栈、异常文本、模块名、密钥；日志只记异常**类型名**。
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from config.logging_config import get_logger

from contexts.medical_qa.interfaces.errors import error_response
from contexts.medical_qa.interfaces.schemas import ErrorCode
from contexts.ops_console.domain.errors import (
    AuthenticationRequired,
    ConflictError,
    NotFoundError,
    OpsError,
    PermissionDenied,
    ValidationError,
)

logger = get_logger(__name__)

__all__ = ["OPS_ERROR_CODES", "register_ops_exception_handlers"]

#: 领域错误 → 业务码
OPS_ERROR_CODES: dict[type[OpsError], ErrorCode] = {
    AuthenticationRequired: ErrorCode.UNAUTHORIZED,
    PermissionDenied: ErrorCode.FORBIDDEN,
    NotFoundError: ErrorCode.NOT_FOUND,
    ConflictError: ErrorCode.CONFLICT,
    ValidationError: ErrorCode.INVALID_REQUEST,
}


def _code_for(exc: OpsError) -> ErrorCode:
    for error_type, code in OPS_ERROR_CODES.items():
        if isinstance(exc, error_type):
            return code
    return ErrorCode.INTERNAL_ERROR


def register_ops_exception_handlers(app: FastAPI) -> None:
    """注册 ops 领域错误映射（由 ``composition.mount_ops`` 调用）。"""

    @app.exception_handler(OpsError)
    async def _ops_error(request: Request, exc: OpsError) -> JSONResponse:
        code = _code_for(exc)
        logger.warning(
            "运维接口可归因错误: %s", code.value, extra={"request_id": getattr(request.state, "request_id", "")}
        )
        # 4xx 允许给出用户可理解的提示；5xx 由 build_error 强制通用文案
        return error_response(code, request, message=str(exc) if code != ErrorCode.INTERNAL_ERROR else None)

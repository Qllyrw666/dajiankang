"""S6 接口层：请求 / 响应 / 统一错误体 Schema 与错误码枚举。

对应需求：
- 14.13.1 请求 = 问题内容；14.13.2 响应 = 回答内容 / 回答状态 / 提示；
- 14.15 接口错误处理：不暴露内部错误、返回明确的错误状态、用户可理解的提示；
- ACC-027 / ACC-030 / ACC-031：错误状态可识别、密钥与内部技术信息不返回；
- 用户裁决（S6 边界 1）：**语义化 HTTP 码 + 统一错误体业务码 + 契约测试**。

设计约束：
- 「所有接口共用同一错误体 schema 和错误码枚举」：任何 4xx / 5xx 响应体
  都严格是 :class:`ErrorResponse` 的三字段 ``code`` / ``message`` / ``request_id``；
- 4xx 表达客户端可归因错误，5xx 表达服务端 / 依赖错误；
- 500 / 503（及所有 5xx）**只返回通用 message + request_id**，
  ``message`` 由 :func:`build_error` 强制覆写为固定文案，杜绝内部错误外泄；
- ``ErrorCode`` → HTTP 状态码的映射是本模块唯一真源，契约测试锁定分类。

分层：本模块只依赖 ``pydantic`` 与 ``domain``（``Answer``），不 import 任何
infrastructure 适配器、不 import fastapi / langgraph / 数据库驱动。
"""

from __future__ import annotations

import unicodedata
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from contexts.medical_qa.domain.entities import Answer

__all__ = [
    "ErrorCode",
    "ERROR_HTTP_STATUS",
    "ERROR_MESSAGES",
    "GENERIC_SERVER_MESSAGE",
    "CLIENT_ERROR_CODES",
    "SERVER_ERROR_CODES",
    "ErrorResponse",
    "AskRequest",
    "AskResponse",
    "HealthResponse",
    "build_error",
    "MAX_QUESTION_LENGTH",
]

# 与 config.Settings.max_question_length / domain.Question.max_length 对齐；
# 契约测试会断言三者一致，避免接口层与领域层校验口径漂移。
MAX_QUESTION_LENGTH = 200


class ErrorCode(str, Enum):
    """统一业务错误码（所有接口、所有 4xx / 5xx 共用）。"""

    # --- 4xx：客户端可归因 ---
    INVALID_REQUEST = "INVALID_REQUEST"          # 缺字段 / 类型错 / 空 / 超长
    QUERY_REJECTED = "QUERY_REJECTED"            # 破坏性、不安全的查询请求
    RATE_LIMITED = "RATE_LIMITED"                # 轻量限流触发
    NOT_FOUND = "NOT_FOUND"                      # 路径不存在
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"    # 方法不允许

    # --- 5xx：服务端 / 依赖错误 ---
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"  # 依赖故障 / 服务不可用
    GATEWAY_TIMEOUT = "GATEWAY_TIMEOUT"          # 处理超时
    INTERNAL_ERROR = "INTERNAL_ERROR"            # 未预期内部异常


#: 错误码 → HTTP 状态码（唯一真源；契约测试断言 4xx / 5xx 分类）
ERROR_HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.INVALID_REQUEST: 400,
    ErrorCode.QUERY_REJECTED: 400,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.METHOD_NOT_ALLOWED: 405,
    ErrorCode.SERVICE_UNAVAILABLE: 503,
    ErrorCode.GATEWAY_TIMEOUT: 504,
    ErrorCode.INTERNAL_ERROR: 500,
}

#: 5xx 统一通用文案：只表达「服务暂时不可用」，不含任何内部错误细节。
GENERIC_SERVER_MESSAGE = "服务暂时不可用，请稍后重试或联系系统维护人员。"

#: 4xx 用户可理解提示；5xx 一律指向通用文案（build_error 会强制覆写）。
ERROR_MESSAGES: dict[ErrorCode, str] = {
    ErrorCode.INVALID_REQUEST: "请求内容不合法，请检查问题内容后重试。",
    ErrorCode.QUERY_REJECTED: "该问题包含不被允许的操作请求，系统已拒绝执行。",
    ErrorCode.RATE_LIMITED: "请求过于频繁，请稍后再试。",
    ErrorCode.NOT_FOUND: "请求的接口不存在，请检查地址。",
    ErrorCode.METHOD_NOT_ALLOWED: "该请求方法不被支持。",
    ErrorCode.SERVICE_UNAVAILABLE: GENERIC_SERVER_MESSAGE,
    ErrorCode.GATEWAY_TIMEOUT: GENERIC_SERVER_MESSAGE,
    ErrorCode.INTERNAL_ERROR: GENERIC_SERVER_MESSAGE,
}

CLIENT_ERROR_CODES: frozenset[ErrorCode] = frozenset(
    code for code, status in ERROR_HTTP_STATUS.items() if 400 <= status < 500
)
SERVER_ERROR_CODES: frozenset[ErrorCode] = frozenset(
    code for code, status in ERROR_HTTP_STATUS.items() if 500 <= status < 600
)


class ErrorResponse(BaseModel):
    """统一错误体：所有 4xx / 5xx 响应严格只有这三个字段。"""

    model_config = ConfigDict(extra="forbid")

    code: ErrorCode
    message: str
    request_id: str


#: 会话 id 白名单：只允许 ASCII 字母数字 + ``_``/``-``，8~64 位。
#: 收紧字符集有三个好处：响应头 latin-1 安全、SQL 参数无注入面、日志不会出现控制字符。
SESSION_ID_PATTERN = r"^[A-Za-z0-9_-]{8,64}$"


class AskRequest(BaseModel):
    """POST /api/v1/ask 请求体（14.13.1：问题内容）。

    ``session_id`` 为**可选**字段（P0 多轮会话）：不传 = 现有单轮行为；
    记忆未启用时即使传了也按单轮处理（不读不写、不回显）。
    """

    model_config = ConfigDict(extra="forbid")

    question: str = Field(..., min_length=1, max_length=MAX_QUESTION_LENGTH)
    session_id: str | None = Field(default=None, pattern=SESSION_ID_PATTERN)

    @field_validator("question")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        # 纯空白 / NFKC 空白折叠后为空 → 客户端可归因错误（400），不进入问答流程。
        text = value.strip()
        if not text:
            raise ValueError("问题内容不能为空")
        # N-2：长度口径与领域层一致——按 NFKC 后的长度判定上限。
        # 否则「200 个 ㍿」会在领域层膨胀成 800 字，被兜底成 400 QUERY_REJECTED
        # （文案「不被允许的操作请求」）而不是可归因的 INVALID_REQUEST。
        # 只校验、不改写文本：返回仍是 strip 后的原文，避免改变缓存键与用户可见内容。
        if len(unicodedata.normalize("NFKC", text)) > MAX_QUESTION_LENGTH:
            raise ValueError("问题内容过长")
        return text


class AskResponse(BaseModel):
    """POST /api/v1/ask 成功响应（14.13.2 + 依据摘要）。

    字段与 ``Answer.to_public_dict()`` 一一对应，外加链路追踪 ``request_id``。
    不暴露内部异常、堆栈、查询语句、模块名或密钥。
    """

    model_config = ConfigDict(extra="forbid")

    answer: str
    status: str
    reliability: str
    notices: list[str]
    query_type: str | None
    evidence_count: int
    sources: list[str]
    degraded: bool
    request_id: str

    @classmethod
    def from_answer(cls, answer: Answer, request_id: str) -> "AskResponse":
        payload: dict[str, Any] = answer.to_public_dict()
        return cls(**payload, request_id=request_id)


class SessionResponse(BaseModel):
    """POST /api/v1/sessions 响应：服务端生成的会话 id（满足同一白名单）。"""

    model_config = ConfigDict(extra="forbid")

    session_id: str


class HealthResponse(BaseModel):
    """GET /api/v1/health 响应（FR-030：反映各依赖状态）。

    进程存活即返回 200，服务健康程度由 ``status`` 字段表达
    （ok / degraded / unavailable），依赖明细是设计内的可观测字段，
    不属于「内部错误」；这样 health 不会产生 5xx，严格满足
    「500/503 只返回通用 message + request_id」的裁决。
    """

    model_config = ConfigDict(extra="forbid")

    status: str
    service: str
    env: str
    dependencies: dict[str, bool]
    request_id: str


def build_error(
    code: ErrorCode,
    request_id: str,
    *,
    message: str | None = None,
) -> ErrorResponse:
    """构造统一错误体；5xx 强制使用通用文案，忽略任何自定义 message。"""
    status = ERROR_HTTP_STATUS[code]
    if status >= 500 or code in SERVER_ERROR_CODES:
        effective = GENERIC_SERVER_MESSAGE
    else:
        effective = message or ERROR_MESSAGES[code]
    return ErrorResponse(code=code, message=effective, request_id=request_id)

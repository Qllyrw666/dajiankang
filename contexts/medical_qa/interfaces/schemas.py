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
  唯一例外是 :data:`PUBLIC_5XX_CODES`（当前仅 ``SERVICE_MAINTENANCE``）：
  它是**设计上可公开**的维护态文案，取 :data:`ERROR_MESSAGES` 里的静态常量，
  同样不接受调用方传入的 message（不新增 5xx 文本通道）；
- ``ErrorCode`` → HTTP 状态码的映射是本模块唯一真源，契约测试锁定分类。

分层：本模块只依赖 ``pydantic`` 与 ``domain``（``Answer``），不 import 任何
infrastructure 适配器、不 import fastapi / langgraph / 数据库驱动。
"""

from __future__ import annotations

import unicodedata
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer

from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.domain.enums import SourceType
from contexts.medical_qa.domain.value_objects import Evidence

__all__ = [
    "ErrorCode",
    "ERROR_HTTP_STATUS",
    "ERROR_MESSAGES",
    "GENERIC_SERVER_MESSAGE",
    "PUBLIC_5XX_CODES",
    "CLIENT_ERROR_CODES",
    "SERVER_ERROR_CODES",
    "ErrorResponse",
    "AskRequest",
    "AskResponse",
    "EvidenceItem",
    "LabeledValue",
    "MetaResponse",
    "HealthResponse",
    "build_error",
    "MAX_QUESTION_LENGTH",
    "EVIDENCE_EXCERPT_CHARS",
    "EVIDENCE_MAX_ITEMS",
]

# 与 config.Settings.max_question_length / domain.Question.max_length 对齐；
# 契约测试会断言三者一致，避免接口层与领域层校验口径漂移。
MAX_QUESTION_LENGTH = 200

#: 结构化依据的展示口径：单条摘录上限与返回条数上限。
#: 摘录是给用户看依据的最小片段，避免把整条 chunk（500 字）塞进响应；
#: 条数上限防止多路召回后响应体膨胀。
EVIDENCE_EXCERPT_CHARS = 200
EVIDENCE_MAX_ITEMS = 8


class ErrorCode(str, Enum):
    """统一业务错误码（所有接口、所有 4xx / 5xx 共用）。"""

    # --- 4xx：客户端可归因 ---
    INVALID_REQUEST = "INVALID_REQUEST"          # 缺字段 / 类型错 / 空 / 超长
    QUERY_REJECTED = "QUERY_REJECTED"            # 破坏性、不安全的查询请求
    RATE_LIMITED = "RATE_LIMITED"                # 轻量限流触发
    NOT_FOUND = "NOT_FOUND"                      # 路径不存在
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"    # 方法不允许
    UNAUTHORIZED = "UNAUTHORIZED"                # 未认证（缺凭证 / 凭证无效 / 已过期）
    FORBIDDEN = "FORBIDDEN"                      # 已认证但无权限（含 CSRF 校验失败）
    CONFLICT = "CONFLICT"                        # 与当前状态冲突（幂等重放 / 破坏性阶段取消等）

    # --- 5xx：服务端 / 依赖错误 ---
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"  # 依赖故障 / 服务不可用
    SERVICE_MAINTENANCE = "SERVICE_MAINTENANCE"  # 入库 / 重建维护期，问答暂时关闭
    GATEWAY_TIMEOUT = "GATEWAY_TIMEOUT"          # 处理超时
    INTERNAL_ERROR = "INTERNAL_ERROR"            # 未预期内部异常


#: 错误码 → HTTP 状态码（唯一真源；契约测试断言 4xx / 5xx 分类）
ERROR_HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.INVALID_REQUEST: 400,
    ErrorCode.QUERY_REJECTED: 400,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.METHOD_NOT_ALLOWED: 405,
    ErrorCode.UNAUTHORIZED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.CONFLICT: 409,
    ErrorCode.SERVICE_UNAVAILABLE: 503,
    ErrorCode.SERVICE_MAINTENANCE: 503,
    ErrorCode.GATEWAY_TIMEOUT: 504,
    ErrorCode.INTERNAL_ERROR: 500,
}

#: 5xx 统一通用文案：只表达「服务暂时不可用」，不含任何内部错误细节。
GENERIC_SERVER_MESSAGE = "服务暂时不可用，请稍后重试或联系系统维护人员。"

#: 可公开的 5xx 错误码：文案是**设计内**的静态常量（维护态提示），
#: 不含任何内部细节；除集合内成员外，所有 5xx 一律强制通用文案。
PUBLIC_5XX_CODES: frozenset[ErrorCode] = frozenset({ErrorCode.SERVICE_MAINTENANCE})

#: 4xx 用户可理解提示；5xx 一律指向通用文案（build_error 会强制覆写），
#: 仅 :data:`PUBLIC_5XX_CODES` 成员使用本表里的静态文案。
ERROR_MESSAGES: dict[ErrorCode, str] = {
    ErrorCode.INVALID_REQUEST: "请求内容不合法，请检查问题内容后重试。",
    ErrorCode.QUERY_REJECTED: "该问题包含不被允许的操作请求，系统已拒绝执行。",
    ErrorCode.RATE_LIMITED: "请求过于频繁，请稍后再试。",
    ErrorCode.NOT_FOUND: "请求的接口不存在，请检查地址。",
    ErrorCode.METHOD_NOT_ALLOWED: "该请求方法不被支持。",
    ErrorCode.UNAUTHORIZED: "登录状态已失效，请重新登录后重试。",
    ErrorCode.FORBIDDEN: "当前账号没有该操作权限。",
    ErrorCode.CONFLICT: "当前状态不允许该操作，请刷新后重试。",
    ErrorCode.SERVICE_UNAVAILABLE: GENERIC_SERVER_MESSAGE,
    ErrorCode.SERVICE_MAINTENANCE: (
        "系统正在执行文献入库或索引重建，问答暂时关闭，请稍后重试。"
    ),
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


class EvidenceItem(BaseModel):
    """一条可读依据（P1-c：`?include_evidence=1` 时返回）。

    只暴露用户可理解的三要素：来源类型、来源名称、摘录；
    ``locator`` 属内部定位信息（模板名 / 文件页块），一律不返回。
    """

    model_config = ConfigDict(extra="forbid")

    source_type: str
    source_name: str
    excerpt: str
    score: float


class AskResponse(BaseModel):
    """POST /api/v1/ask 成功响应（14.13.2 + 依据摘要）。

    字段与 ``Answer.to_public_dict()`` 一一对应，外加链路追踪 ``request_id``。
    不暴露内部异常、堆栈、查询语句、模块名或密钥。

    ``evidence`` 是**可选增量字段**：仅当请求带 ``?include_evidence=1`` 时出现；
    默认序列化时该键被整体省略，因此既有 9 字段契约对老客户端保持不变
    （见 :func:`model_serializer` 与 ``tests/e2e/test_s6_api.py`` 的字段集断言）。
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
    evidence: list[EvidenceItem] | None = None
    #: 调试 trace（白名单 5 键）：只有 ``include_trace=1`` 且开关/环境都允许时才出现，
    #: 默认整体省略，既有 9 字段契约对老客户端不变
    trace: dict[str, Any] | None = None

    @model_serializer(mode="wrap")
    def _omit_absent_evidence(self, handler: Any) -> Any:
        """未请求结构化依据 / trace 时不输出 ``null``，保住默认字段集。"""
        data = handler(self)
        if isinstance(data, dict):
            if data.get("evidence") is None:
                data.pop("evidence", None)
            if data.get("trace") is None:
                data.pop("trace", None)
        return data

    @classmethod
    def from_answer(
        cls,
        answer: Answer,
        request_id: str,
        *,
        include_evidence: bool = False,
        trace: dict[str, Any] | None = None,
    ) -> "AskResponse":
        payload: dict[str, Any] = answer.to_public_dict()
        evidence = _build_evidence(answer) if include_evidence else None
        return cls(**payload, request_id=request_id, evidence=evidence, trace=trace)


def _build_evidence(answer: Answer) -> list[EvidenceItem]:
    """把领域证据转成可展示片段：截断、去内部定位、按 score 取前 N 条。"""
    items: list[EvidenceItem] = []
    for item in answer.evidence.top(EVIDENCE_MAX_ITEMS):
        items.append(
            EvidenceItem(
                source_type=item.source_type.value,
                source_name=_safe_source_name(item),
                excerpt=_truncate(item.content, EVIDENCE_EXCERPT_CHARS),
                score=round(float(item.score), 4),
            )
        )
    return items


def _safe_source_name(item: Evidence) -> str:
    """来源名只保留可读标识，剥掉目录（Windows / POSIX 分隔符都处理）。

    图谱依据的 ``source_name`` 是模板名（如「知识图谱/Disease」），basename 后只剩
    ``Disease``，对用户没有意义；优先用 metadata 里的主体实体名（如「难产」）。
    """
    if item.source_type is SourceType.KNOWLEDGE_GRAPH:
        subject = str(item.metadata.get("entity") or "").strip()
        if subject:
            return _truncate(subject, 40)
        return "知识图谱查询"

    raw = (item.source_name or "").strip().replace("\\", "/")
    name = raw.rsplit("/", 1)[-1].strip()
    return _truncate(name, 80) or "未标注来源"


def _truncate(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


class LabeledValue(BaseModel):
    """``/meta`` 的标签对：值固定为后端枚举值，label 为唯一中文口径。"""

    model_config = ConfigDict(extra="forbid")

    value: str
    label: str


class MetaResponse(BaseModel):
    """GET /meta：问答标签与限制的只读反向暴露（无 PII、无密钥）。

    前端用它驱动下拉/标签，避免 22 个问题类型、4 个来源、4 个可靠性等级
    在两侧各维护一份而持续漂移；``max_question_length`` 与
    ``disclaimer`` 也由后端唯一真源提供。
    """

    model_config = ConfigDict(extra="forbid")

    query_types: list[LabeledValue]
    sources: list[LabeledValue]
    reliability_levels: list[LabeledValue]
    max_question_length: int
    disclaimer: str
    #: 会话记忆是否装配：false 时前端直接按单轮模式调用，
    #: 不必再打一次 `POST /sessions` 吃 404（控制台会留一条失败请求）
    conversation_memory: bool = False
    #: 调试 trace 是否可请求（= 配置开关）；**只给布尔位，不列键名**——
    #: 键名一旦进 /meta 就成了对外契约，以后删是破坏性变更
    trace_available: bool = False
    #: 非关键依赖：其不可用不应被展示成「服务故障」。
    #: 口径由后端给，前端不再自己硬编码集合（避免 UI 与 /health 各说一套）。
    optional_dependencies: list[str] = Field(default_factory=list)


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
    """构造统一错误体。

    - 5xx 强制使用通用文案，忽略任何自定义 message；
    - :data:`PUBLIC_5XX_CODES` 成员改用 :data:`ERROR_MESSAGES` 的静态文案，
      同样**忽略**调用方 message —— 不新增「调用方可覆盖 5xx 文案」的通道；
    - 4xx 允许调用方给出更具体的用户可理解提示。
    """
    status = ERROR_HTTP_STATUS[code]
    if code in PUBLIC_5XX_CODES:
        effective = ERROR_MESSAGES[code]
    elif status >= 500 or code in SERVER_ERROR_CODES:
        effective = GENERIC_SERVER_MESSAGE
    else:
        effective = message or ERROR_MESSAGES[code]
    return ErrorResponse(code=code, message=effective, request_id=request_id)

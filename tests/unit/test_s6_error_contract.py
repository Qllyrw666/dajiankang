"""S6 批次 6.1 单测：统一错误体 / 错误码枚举 / 全局异常映射契约。

用户裁决（S6 边界 1）：语义化 HTTP 码 + 统一错误体业务码 + 契约测试。
本文件锁定：
- ErrorCode 与 HTTP 状态映射的 4xx / 5xx 分类，枚举与映射一一对应；
- 所有错误响应严格三字段（code / message / request_id），5xx 通用文案；
- RequestValidationError / HTTPException / InfrastructureError / 未预期异常
  全部收敛为统一错误体，且不泄露堆栈、密钥、连接串、模块名、查询语句；
- request_id 贯穿响应体与 X-Request-ID 头，合法传入复用、非法替换；
- AskRequest / AskResponse / HealthResponse 的 schema 契约与领域层对齐；
- 单个请求失败不影响后续正常请求（14.15 最后一条）。

纯单元测试：不连 Neo4j / Milvus / Redis / LLM，不加载模型。
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from config.settings import get_settings
from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.domain.enums import AnswerStatus, ReliabilityLevel, SourceType
from contexts.medical_qa.domain.value_objects import Evidence, EvidenceBundle, Question
from contexts.medical_qa.infrastructure.errors import ServiceUnavailableError
from contexts.medical_qa.interfaces.errors import (
    REQUEST_ID_HEADER,
    ApiError,
    RequestIdMiddleware,
    get_request_id,
    new_request_id,
    register_exception_handlers,
)
from contexts.medical_qa.interfaces.schemas import (
    CLIENT_ERROR_CODES,
    ERROR_HTTP_STATUS,
    ERROR_MESSAGES,
    GENERIC_SERVER_MESSAGE,
    MAX_QUESTION_LENGTH,
    PUBLIC_5XX_CODES,
    SERVER_ERROR_CODES,
    AskRequest,
    AskResponse,
    ErrorCode,
    ErrorResponse,
    HealthResponse,
    build_error,
)

pytestmark = pytest.mark.unit

_SECRET = "sk-INTERNAL-SECRET-1234567890"
_CONN = "neo4j://internal-host:7687"


# ---------------- 枚举与映射契约 ----------------

def test_error_code_enum_is_fully_mapped():
    assert set(ERROR_HTTP_STATUS) == set(ErrorCode)
    assert set(ERROR_MESSAGES) == set(ErrorCode)
    # A0：新增 UNAUTHORIZED / FORBIDDEN / CONFLICT / SERVICE_MAINTENANCE 四个码
    assert len(ErrorCode) == 12


def test_4xx_codes_are_client_errors_and_5xx_are_server_errors():
    assert CLIENT_ERROR_CODES | SERVER_ERROR_CODES == set(ErrorCode)
    assert CLIENT_ERROR_CODES.isdisjoint(SERVER_ERROR_CODES)
    for code in CLIENT_ERROR_CODES:
        assert 400 <= ERROR_HTTP_STATUS[code] < 500, code
    for code in SERVER_ERROR_CODES:
        assert 500 <= ERROR_HTTP_STATUS[code] < 600, code


def test_specific_http_status_mapping():
    assert ERROR_HTTP_STATUS[ErrorCode.INVALID_REQUEST] == 400
    assert ERROR_HTTP_STATUS[ErrorCode.QUERY_REJECTED] == 400
    assert ERROR_HTTP_STATUS[ErrorCode.RATE_LIMITED] == 429
    assert ERROR_HTTP_STATUS[ErrorCode.NOT_FOUND] == 404
    assert ERROR_HTTP_STATUS[ErrorCode.METHOD_NOT_ALLOWED] == 405
    assert ERROR_HTTP_STATUS[ErrorCode.SERVICE_UNAVAILABLE] == 503
    assert ERROR_HTTP_STATUS[ErrorCode.GATEWAY_TIMEOUT] == 504
    assert ERROR_HTTP_STATUS[ErrorCode.INTERNAL_ERROR] == 500


def test_error_messages_are_user_facing_and_5xx_generic():
    for code in ErrorCode:
        assert ERROR_MESSAGES[code]
        assert "Traceback" not in ERROR_MESSAGES[code]
        assert _SECRET not in ERROR_MESSAGES[code]
    # A0：可公开的 5xx（维护态）用静态文案，其余 5xx 仍是通用文案
    for code in SERVER_ERROR_CODES - PUBLIC_5XX_CODES:
        assert ERROR_MESSAGES[code] == GENERIC_SERVER_MESSAGE
    for code in PUBLIC_5XX_CODES:
        assert ERROR_MESSAGES[code] != GENERIC_SERVER_MESSAGE


def test_build_error_forces_generic_message_for_all_5xx():
    for code in SERVER_ERROR_CODES - PUBLIC_5XX_CODES:
        body = build_error(code, "rid-1", message="内部细节：" + _SECRET + _CONN)
        assert body.code is code
        assert body.message == GENERIC_SERVER_MESSAGE
        assert _SECRET not in body.message and _CONN not in body.message


def test_build_error_public_5xx_uses_static_text_and_ignores_caller_message():
    """A0：可公开 5xx 只用 ERROR_MESSAGES 静态文案，不接受调用方覆盖。"""
    for code in PUBLIC_5XX_CODES:
        body = build_error(code, "rid-1", message="内部细节：" + _SECRET + _CONN)
        assert body.code is code
        assert body.message == ERROR_MESSAGES[code]
        assert _SECRET not in body.message and _CONN not in body.message


def test_build_error_allows_user_hint_for_4xx():
    body = build_error(ErrorCode.INVALID_REQUEST, "rid-1", message="问题内容不能为空")
    assert body.message == "问题内容不能为空"


def test_error_response_has_exactly_three_fields():
    body = build_error(ErrorCode.INTERNAL_ERROR, "rid-1")
    assert set(ErrorResponse.model_fields) == {"code", "message", "request_id"}
    dumped = body.model_dump(mode="json")
    assert set(dumped) == {"code", "message", "request_id"}
    assert dumped["code"] == "INTERNAL_ERROR"
    with pytest.raises(Exception):
        ErrorResponse(
            code=ErrorCode.INTERNAL_ERROR, message="x", request_id="y",
            extra=1,  # type: ignore[call-arg]
        )


def test_request_id_format():
    rid = new_request_id()
    assert len(rid) == 32 and rid.isalnum()


# ---------------- 请求 / 响应 schema 契约 ----------------

def test_ask_request_rejects_blank_overlong_and_extra_fields():
    assert AskRequest(question="难产有哪些症状").question == "难产有哪些症状"
    for bad in ("", "   ", "\t\n", "x" * (MAX_QUESTION_LENGTH + 1)):
        with pytest.raises(Exception):
            AskRequest(question=bad)
    with pytest.raises(Exception):
        AskRequest(question="ok", unexpected=1)  # type: ignore[call-arg]
    with pytest.raises(Exception):
        AskRequest(question=123)  # type: ignore[arg-type]


def test_question_length_limit_aligned_with_settings_and_domain():
    assert MAX_QUESTION_LENGTH == get_settings().max_question_length
    assert Question("x").max_length == MAX_QUESTION_LENGTH


def test_ask_response_matches_answer_public_dict():
    bundle = EvidenceBundle()
    bundle.add(Evidence("依据内容", SourceType.KNOWLEDGE_GRAPH, "知识图谱/Disease"))
    answer = Answer.success(
        "这是回答", evidence=bundle, query_type=None, reliability=ReliabilityLevel.SUPPORTED
    )
    body = AskResponse.from_answer(answer, "rid-1")
    # P1-c 起 model 多一个可选 evidence 字段；W1 起再多一个可选 trace 字段。
    # 两者默认序列化都会整体省略，因此线上 JSON 仍是既有 9 字段
    # （e2e 的字段集断言同步锁定这一点）。
    assert set(AskResponse.model_fields) == set(answer.to_public_dict()) | {
        "request_id",
        "evidence",
        "trace",
    }
    assert "evidence" not in body.model_dump(mode="json")
    assert "trace" not in body.model_dump(mode="json")
    assert body.answer == answer.render()
    assert body.status == AnswerStatus.OK.value
    assert body.evidence_count == 1
    assert body.sources == [SourceType.KNOWLEDGE_GRAPH.value]
    assert body.request_id == "rid-1"


def test_health_response_fields():
    body = HealthResponse(
        status="degraded", service="svc", env="test",
        dependencies={"knowledge_graph": True, "cache": False}, request_id="rid-1",
    )
    assert set(HealthResponse.model_fields) == {
        "status", "service", "env", "dependencies", "request_id"
    }
    assert body.dependencies["cache"] is False


# ---------------- 全局异常映射（最小 app + TestClient） ----------------

def _mini_app() -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(RequestIdMiddleware)
    register_exception_handlers(app)

    @app.post("/api/v1/ask")
    async def ask(payload: AskRequest) -> dict:
        if payload.question == "boom":
            raise RuntimeError(f"内部异常 {_SECRET} {_CONN}")
        if payload.question == "infra":
            raise ServiceUnavailableError(f"依赖故障 {_CONN}")
        if payload.question == "reject":
            raise ApiError(ErrorCode.QUERY_REJECTED)
        return {"status": "ok", "question": payload.question}

    return app


def _client() -> TestClient:
    # 未预期异常需关闭 TestClient 的自动重抛，才能拿到 500 统一错误体
    return TestClient(_mini_app(), raise_server_exceptions=False)


def _assert_unified_error(response, code: ErrorCode, status: int, *, generic: bool = False):
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"code", "message", "request_id"}, body
    assert body["code"] == code.value
    assert body["request_id"]
    assert response.headers[REQUEST_ID_HEADER] == body["request_id"]
    if generic:
        assert body["message"] == GENERIC_SERVER_MESSAGE
    for leak in ("Traceback", _SECRET, _CONN, "RuntimeError", "neo4j",
                 "pymilvus", "ModuleNotFound", "File \""):
        assert leak not in response.text, f"错误体泄露内部信息: {leak}"
    return body


def test_validation_error_is_unified_400():
    with _client() as c:
        r = c.post("/api/v1/ask", json={"question": ""})
        _assert_unified_error(r, ErrorCode.INVALID_REQUEST, 400)
        assert "空" in r.json()["message"] or "不合法" in r.json()["message"]


def test_overlong_question_is_unified_400():
    with _client() as c:
        r = c.post("/api/v1/ask", json={"question": "x" * (MAX_QUESTION_LENGTH + 1)})
        body = _assert_unified_error(r, ErrorCode.INVALID_REQUEST, 400)
        assert "过长" in body["message"] or "不合法" in body["message"]


def test_missing_and_wrong_type_fields_are_unified_400():
    with _client() as c:
        for payload in ({}, {"question": 123}, {"question": "ok", "extra": 1}):
            _assert_unified_error(
                c.post("/api/v1/ask", json=payload), ErrorCode.INVALID_REQUEST, 400
            )


def test_unknown_path_is_unified_404():
    with _client() as c:
        _assert_unified_error(c.get("/api/v1/nope"), ErrorCode.NOT_FOUND, 404)


def test_method_not_allowed_is_unified_405():
    with _client() as c:
        _assert_unified_error(c.get("/api/v1/ask"), ErrorCode.METHOD_NOT_ALLOWED, 405)


def test_api_error_rejected_is_unified_400():
    with _client() as c:
        _assert_unified_error(
            c.post("/api/v1/ask", json={"question": "reject"}),
            ErrorCode.QUERY_REJECTED, 400,
        )


def test_infrastructure_error_is_unified_503_generic():
    with _client() as c:
        _assert_unified_error(
            c.post("/api/v1/ask", json={"question": "infra"}),
            ErrorCode.SERVICE_UNAVAILABLE, 503, generic=True,
        )


def test_unexpected_exception_is_unified_500_generic_and_no_leak():
    with _client() as c:
        _assert_unified_error(
            c.post("/api/v1/ask", json={"question": "boom"}),
            ErrorCode.INTERNAL_ERROR, 500, generic=True,
        )


def test_request_id_reused_when_valid_and_replaced_when_invalid():
    with _client() as c:
        r = c.post("/api/v1/ask", json={"question": "ok"},
                   headers={REQUEST_ID_HEADER: "caller-rid-0001"})
        assert r.headers[REQUEST_ID_HEADER] == "caller-rid-0001"

        bad = "bad\r\ninjected: 1"
        r2 = c.post("/api/v1/ask", json={"question": "ok"},
                    headers={REQUEST_ID_HEADER: bad})
        rid2 = r2.headers[REQUEST_ID_HEADER]
        assert rid2 != bad and "\r" not in rid2 and "\n" not in rid2
        assert len(rid2) == 32


def test_normal_requests_unaffected_by_other_failures():
    with _client() as c:
        c.post("/api/v1/ask", json={"question": "boom"})
        r = c.post("/api/v1/ask", json={"question": "难产有哪些症状"})
        assert r.status_code == 200
        assert r.json()["status"] == "ok"
        assert r.headers[REQUEST_ID_HEADER]


def test_get_request_id_falls_back_safely():
    req = type("Req", (), {"state": type("S", (), {})()})()
    assert len(get_request_id(req)) == 32  # type: ignore[arg-type]

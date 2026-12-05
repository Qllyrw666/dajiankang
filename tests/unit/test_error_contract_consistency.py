"""A0 错误码契约一致性：三个字典键集一致 + 新码不污染员工端 5 个既有接口。

锁定两件事：

1. ``ErrorCode`` / ``ERROR_HTTP_STATUS`` / ``ERROR_MESSAGES`` 三者键集完全一致
   （``build_error`` 对两张表都是**直接下标**，漏配即 KeyError → 500）；
2. 新增的四个码（UNAUTHORIZED / FORBIDDEN / CONFLICT / SERVICE_MAINTENANCE）
   只服务管理后台，**既有 5 个接口在任何输入下都不返回它们**——包括匿名调用
   ``POST /api/v1/ask``、畸形请求体、非法路径、异常/超时/限流路径。

纯单元测试：注入替身服务，不连 Neo4j / Milvus / Redis / LLM，不加载模型。
"""

from __future__ import annotations

import inspect
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from config.settings import get_settings
from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.domain.enums import ReliabilityLevel
from contexts.medical_qa.infrastructure.errors import ServiceUnavailableError
from contexts.medical_qa.interfaces.app import create_app
from contexts.medical_qa.interfaces.schemas import (
    ERROR_HTTP_STATUS,
    ERROR_MESSAGES,
    GENERIC_SERVER_MESSAGE,
    PUBLIC_5XX_CODES,
    ErrorCode,
    build_error,
)

pytestmark = pytest.mark.unit

_PREFIX = get_settings().api_prefix

#: A0 新增的四个码：员工端 5 个接口一律不得返回。
NEW_CODES = frozenset(
    {
        ErrorCode.UNAUTHORIZED,
        ErrorCode.FORBIDDEN,
        ErrorCode.CONFLICT,
        ErrorCode.SERVICE_MAINTENANCE,
    }
)


class _StubService:
    """最小接口替身：``ask`` / ``health``（可注入异常与延迟）。"""

    def __init__(
        self,
        *,
        answer: Answer | None = None,
        exc: BaseException | None = None,
        delay: float = 0.0,
    ) -> None:
        self._answer = answer or Answer.success(
            "这是替身回答。", reliability=ReliabilityLevel.SUPPORTED
        )
        self._exc = exc
        self._delay = delay
        self.ask_count = 0

    def ask(self, question: str) -> Answer:
        self.ask_count += 1
        if self._delay:
            time.sleep(self._delay)
        if self._exc:
            raise self._exc
        return self._answer

    def health(self) -> dict[str, bool]:
        return {"knowledge_graph": True, "documents": True, "llm": True, "cache": False}


def _client(service: Any | None = None, **kwargs: Any) -> TestClient:
    app = create_app(service=service, enable_rate_limit=False, **kwargs)
    return TestClient(app, raise_server_exceptions=False)


def _error_code(response: Any) -> str | None:
    """取响应体里的业务错误码；成功响应 / 非 JSON 响应返回 None。"""
    try:
        body = response.json()
    except Exception:  # pragma: no cover - 非 JSON 响应
        return None
    if isinstance(body, dict) and isinstance(body.get("code"), str):
        return body["code"]
    return None


# ---------------- 三个字典键集一致 ----------------


def test_three_error_dictionaries_have_identical_key_sets():
    assert set(ErrorCode) == set(ERROR_HTTP_STATUS)
    assert set(ErrorCode) == set(ERROR_MESSAGES)


def test_new_codes_are_mapped_and_classified():
    assert ERROR_HTTP_STATUS[ErrorCode.UNAUTHORIZED] == 401
    assert ERROR_HTTP_STATUS[ErrorCode.FORBIDDEN] == 403
    assert ERROR_HTTP_STATUS[ErrorCode.CONFLICT] == 409
    assert ERROR_HTTP_STATUS[ErrorCode.SERVICE_MAINTENANCE] == 503
    assert PUBLIC_5XX_CODES == frozenset({ErrorCode.SERVICE_MAINTENANCE})
    for code in NEW_CODES:
        assert ERROR_MESSAGES[code]
        assert "Traceback" not in ERROR_MESSAGES[code]


def test_build_error_exposes_no_5xx_message_override_channel():
    """不新增「调用方可覆盖 5xx 文案」的参数：签名仍是 code/request_id/message。"""
    assert set(inspect.signature(build_error).parameters) == {
        "code",
        "request_id",
        "message",
    }
    for code in PUBLIC_5XX_CODES:
        body = build_error(code, "rid-1", message="调用方试图覆盖")
        assert body.message == ERROR_MESSAGES[code]
        assert body.message != GENERIC_SERVER_MESSAGE


# ---------------- 新码不污染员工端 5 个既有接口 ----------------

#: (method, path, json/params/content) —— 覆盖正常、空、超长、类型错、多余字段、
#: 非法 session_id、非 JSON 请求体、错误方法、未知路径等输入面。
_HOSTILE_REQUESTS: tuple[tuple[str, str, dict[str, Any]], ...] = (
    ("POST", f"{_PREFIX}/ask", {"json": {"question": "难产有哪些症状"}}),
    ("POST", f"{_PREFIX}/ask", {"json": {"question": ""}}),
    ("POST", f"{_PREFIX}/ask", {"json": {"question": "   "}}),
    ("POST", f"{_PREFIX}/ask", {"json": {"question": "问" * 500}}),
    ("POST", f"{_PREFIX}/ask", {"json": {"question": 123}}),
    ("POST", f"{_PREFIX}/ask", {"json": {"question": None}}),
    ("POST", f"{_PREFIX}/ask", {"json": {"question": "ok", "unexpected": 1}}),
    ("POST", f"{_PREFIX}/ask", {"json": {}}),
    ("POST", f"{_PREFIX}/ask", {"json": {"question": "ok", "session_id": "bad id!"}}),
    ("POST", f"{_PREFIX}/ask", {"content": b"{not-json", "headers": {"Content-Type": "application/json"}}),
    ("POST", f"{_PREFIX}/ask", {"params": {"include_evidence": "1", "include_trace": "1"},
                               "json": {"question": "难产有哪些症状"}}),
    ("GET", f"{_PREFIX}/ask", {}),
    ("PUT", f"{_PREFIX}/ask", {}),
    ("POST", f"{_PREFIX}/sessions", {}),
    ("DELETE", f"{_PREFIX}/sessions/abc12345", {}),
    ("DELETE", f"{_PREFIX}/sessions/..%2F..%2Fetc", {}),
    ("GET", f"{_PREFIX}/sessions", {}),
    ("GET", f"{_PREFIX}/meta", {}),
    ("GET", f"{_PREFIX}/health", {}),
    ("GET", "/health", {}),
    ("GET", f"{_PREFIX}/not-exist", {}),
    ("POST", f"{_PREFIX}/not-exist", {}),
    ("GET", "/admin", {}),
    ("GET", f"{_PREFIX}/admin/overview", {}),
    ("POST", f"{_PREFIX}/auth/login", {"json": {"username": "x", "password": "y"}}),
)


@pytest.mark.parametrize("method,path,kwargs", _HOSTILE_REQUESTS)
def test_existing_endpoints_never_return_new_codes(method: str, path: str, kwargs: dict[str, Any]):
    with _client(_StubService()) as client:
        response = client.request(method, path, **kwargs)
    code = _error_code(response)
    if code is not None:
        assert code not in {c.value for c in NEW_CODES}, (
            f"{method} {path} 返回了新错误码 {code}（员工端契约被污染）"
        )


def test_anonymous_ask_still_succeeds_without_credentials():
    """匿名 /ask 照旧可用：不带 Cookie / Bearer 也返回 200。"""
    with _client(_StubService()) as client:
        response = client.post(f"{_PREFIX}/ask", json={"question": "难产有哪些症状"})
    assert response.status_code == 200, response.text
    assert _error_code(response) is None


def test_credentials_on_ask_do_not_change_error_semantics():
    """带 Cookie / Bearer / 跨站 Origin 也不引入 401 / 403。"""
    headers = {
        "Cookie": "xinglin_sid=whatever",
        "Authorization": "Bearer xlk_deadbeef",
        "Origin": "https://evil.example.com",
    }
    with _client(_StubService()) as client:
        ok = client.post(f"{_PREFIX}/ask", json={"question": "难产有哪些症状"}, headers=headers)
        bad = client.post(f"{_PREFIX}/ask", json={"question": ""}, headers=headers)
    assert ok.status_code == 200
    assert bad.status_code == 400
    assert _error_code(bad) == ErrorCode.INVALID_REQUEST.value


@pytest.mark.parametrize(
    "service_kwargs,expected",
    [
        ({}, 200),
        ({"exc": ServiceUnavailableError()}, 503),
        ({"exc": RuntimeError("内部细节 sk-SECRET-1234567890")}, 500),
        ({"answer": Answer.rejected()}, 400),
    ],
)
def test_ask_failure_paths_keep_existing_codes(service_kwargs: dict[str, Any], expected: int):
    with _client(_StubService(**service_kwargs)) as client:
        response = client.post(f"{_PREFIX}/ask", json={"question": "难产有哪些症状"})
    assert response.status_code == expected, response.text
    code = _error_code(response)
    if expected == 200:
        assert code is None
    else:
        assert code is not None and code not in {c.value for c in NEW_CODES}


def test_ask_timeout_keeps_gateway_timeout_code():
    with _client(_StubService(delay=0.4), ask_timeout_seconds=0.05) as client:
        response = client.post(f"{_PREFIX}/ask", json={"question": "难产有哪些症状"})
    assert response.status_code == 504
    assert _error_code(response) == ErrorCode.GATEWAY_TIMEOUT.value


def test_rate_limited_ask_keeps_rate_limited_code():
    app = create_app(
        service=_StubService(),
        enable_rate_limit=True,
        rate_limit_max_requests=1,
        rate_limit_window_seconds=60.0,
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        first = client.post(f"{_PREFIX}/ask", json={"question": "难产有哪些症状"})
        second = client.post(f"{_PREFIX}/ask", json={"question": "难产有哪些症状"})
    assert first.status_code == 200
    assert second.status_code == 429
    assert _error_code(second) == ErrorCode.RATE_LIMITED.value


def test_health_and_meta_are_unchanged_for_anonymous_callers():
    with _client(_StubService()) as client:
        meta = client.get(f"{_PREFIX}/meta")
        health = client.get(f"{_PREFIX}/health")
        liveness = client.get("/health")
    assert meta.status_code == 200 and _error_code(meta) is None
    assert health.status_code == 200 and _error_code(health) is None
    assert liveness.status_code == 200 and liveness.json()["status"] == "ok"


def test_answer_status_service_unavailable_keeps_existing_code():
    with _client(_StubService(answer=Answer.unavailable())) as client:
        response = client.post(f"{_PREFIX}/ask", json={"question": "难产有哪些症状"})
    assert response.status_code == 503
    assert _error_code(response) == ErrorCode.SERVICE_UNAVAILABLE.value

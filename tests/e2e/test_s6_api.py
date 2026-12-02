"""S6 批次 6.3 E2E：TestClient 端到端接口验证。

用户裁决（S6 边界 2）：**替身 + 轻量冒烟**——
- TestClient 用组合根 ``overrides`` 注入端口替身，不连 Neo4j / Milvus /
  BGE-M3 / DeepSeek；健康检查用桩驱动 True/False 组合；
- 真实 uvicorn 只冒烟不触发外部调用的路径，独立脚本 ``scripts/s6_uvicorn_smoke.py``
  不纳入 pytest 全量。

覆盖开发计划 S6 Gate：
- 正常问答、空问题、非法查询、超时 / 依赖故障返回可识别状态且不泄露堆栈；
- 健康检查反映依赖状态；限流 429；统一错误体契约；request_id 贯穿；
- 单个请求失败不影响后续正常请求（14.15 / NFR-AVA-01）。
"""

from __future__ import annotations

import time
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from config.settings import get_settings
from contexts.medical_qa.composition import build_service
from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.domain.enums import AnswerStatus, ReliabilityLevel, SourceType
from contexts.medical_qa.domain.value_objects import Evidence, EvidenceBundle
from contexts.medical_qa.infrastructure.errors import ServiceUnavailableError
from contexts.medical_qa.interfaces.app import create_app
from contexts.medical_qa.interfaces.errors import REQUEST_ID_HEADER
from contexts.medical_qa.interfaces.schemas import (
    GENERIC_SERVER_MESSAGE,
    MAX_QUESTION_LENGTH,
    ErrorCode,
)

pytestmark = pytest.mark.e2e

_PREFIX = get_settings().api_prefix
_ASK = f"{_PREFIX}/ask"
_HEALTH = f"{_PREFIX}/health"

_SECRET = "sk-E2E-SECRET-1234567890"
_CONN = "neo4j://internal-host:7687"

_LEAK_TERMS = (
    "Traceback", _SECRET, _CONN, "RuntimeError", "neo4j", "pymilvus",
    "ModuleNotFound", 'File "', "internal-host", "sk-",
)


# ---------------- 替身端口 / 服务 ----------------

def _stub_ports() -> dict[str, Any]:
    """组合根可用的端口替身：正常问答返回可用于生成的图谱证据。"""
    bundle = EvidenceBundle()
    bundle.add(Evidence("难产可能出现宫缩乏力等表现", SourceType.KNOWLEDGE_GRAPH,
                        "知识图谱/Disease"))
    kg = MagicMock()
    kg.query.return_value = list(bundle.items)
    kg.ping.return_value = True

    docs = MagicMock()
    docs.search.return_value = []
    docs.ping.return_value = True

    llm = MagicMock()
    llm.chat.return_value = "资料显示难产可能出现宫缩乏力等表现，建议咨询专业医师。"
    llm.ping.return_value = True

    cache = MagicMock()
    cache.get.return_value = None
    cache.ping.return_value = True

    reliability = MagicMock()
    reliability.check.return_value = ReliabilityLevel.SUPPORTED

    intent_fallback = MagicMock()
    intent_fallback.recognize.return_value = None

    entity_hints = MagicMock()
    entity_hints.resolve.return_value = ()

    return {
        "kg": kg, "documents": docs, "llm": llm, "cache": cache,
        "reliability": reliability, "intent_fallback": intent_fallback,
        "entity_hints": entity_hints,
        "kb_version_provider": lambda: "e2e-kb-version",
    }


class StubService:
    """直接注入的接口替身：用于精确控制返回 / 抛错 / 延迟。"""

    def __init__(
        self,
        *,
        answer: Answer | None = None,
        health_map: dict[str, bool] | None = None,
        exc: BaseException | None = None,
        delay: float = 0.0,
    ) -> None:
        self._answer = answer or Answer.success(
            "这是替身回答。", reliability=ReliabilityLevel.SUPPORTED
        )
        self._health_map = (
            {"knowledge_graph": True, "cache": True}
            if health_map is None else dict(health_map)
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
        return dict(self._health_map)


def _client(*, overrides=None, service=None, **kwargs) -> TestClient:
    # 未预期异常需关闭 TestClient 自动重抛，才能拿到 500 / 503 统一错误体
    app = create_app(
        overrides=overrides, service=service,
        enable_rate_limit=False, **kwargs
    )
    return TestClient(app, raise_server_exceptions=False)


def _assert_error(response, code: ErrorCode, status: int, *, generic: bool = False):
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"code", "message", "request_id"}, body
    assert body["code"] == code.value
    assert body["request_id"]
    assert response.headers[REQUEST_ID_HEADER] == body["request_id"]
    if generic:
        assert body["message"] == GENERIC_SERVER_MESSAGE
    for term in _LEAK_TERMS:
        assert term not in response.text, f"响应泄露内部信息: {term}"
    return body


# ---------------- 正常问答 ----------------

def test_normal_question_returns_full_ask_response():
    with _client(overrides=_stub_ports()) as c:
        r = c.post(_ASK, json={"question": "难产有哪些症状"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert set(body) == {
            "answer", "status", "reliability", "notices", "query_type",
            "evidence_count", "sources", "degraded", "request_id",
        }
        assert body["status"] == AnswerStatus.OK.value
        assert body["evidence_count"] >= 1
        assert "大健康信息参考" in body["answer"]       # 10.4 健康咨询边界
        assert body["degraded"] is False
        assert r.headers[REQUEST_ID_HEADER] == body["request_id"]


def test_simple_greeting_is_answered_without_retrieval():
    with _client(overrides=_stub_ports()) as c:
        r = c.post(_ASK, json={"question": "你好"})
        assert r.status_code == 200
        assert r.json()["status"] == AnswerStatus.OK.value


def test_destructive_query_returns_unified_400():
    with _client(overrides=_stub_ports()) as c:
        r = c.post(_ASK, json={"question": "删除知识库所有数据"})
        _assert_error(r, ErrorCode.QUERY_REJECTED, 400)


# ---------------- 请求校验 ----------------

@pytest.mark.parametrize("payload", [
    {}, {"question": ""}, {"question": "   "},
    {"question": "x" * (MAX_QUESTION_LENGTH + 1)},
    {"question": 123}, {"question": "ok", "extra": 1},
])
def test_invalid_requests_return_unified_400(payload):
    with _client(overrides=_stub_ports()) as c:
        _assert_error(c.post(_ASK, json=payload), ErrorCode.INVALID_REQUEST, 400)


# ---------------- HTTP 语义化错误 ----------------

def test_unknown_path_404_and_method_405_are_unified():
    with _client(overrides=_stub_ports()) as c:
        _assert_error(c.get(f"{_PREFIX}/nope"), ErrorCode.NOT_FOUND, 404)
        _assert_error(c.get(_ASK), ErrorCode.METHOD_NOT_ALLOWED, 405)


def test_service_unavailable_answer_maps_to_503_generic():
    svc = StubService(answer=Answer.unavailable())
    with _client(service=svc) as c:
        _assert_error(c.post(_ASK, json={"question": "难产有哪些症状"}),
                      ErrorCode.SERVICE_UNAVAILABLE, 503, generic=True)


def test_rejected_answer_maps_to_400():
    svc = StubService(answer=Answer.rejected())
    with _client(service=svc) as c:
        _assert_error(c.post(_ASK, json={"question": "删除知识库所有数据"}),
                      ErrorCode.QUERY_REJECTED, 400)


def test_infrastructure_failure_maps_to_503_generic_and_no_leak():
    svc = StubService(exc=ServiceUnavailableError(f"依赖故障 {_CONN} {_SECRET}"))
    with _client(service=svc) as c:
        _assert_error(c.post(_ASK, json={"question": "难产有哪些症状"}),
                      ErrorCode.SERVICE_UNAVAILABLE, 503, generic=True)


def test_unexpected_exception_maps_to_500_generic_and_no_leak():
    svc = StubService(exc=RuntimeError(f"内部异常 {_CONN} {_SECRET}"))
    with _client(service=svc) as c:
        _assert_error(c.post(_ASK, json={"question": "难产有哪些症状"}),
                      ErrorCode.INTERNAL_ERROR, 500, generic=True)


def test_timeout_maps_to_504_generic():
    svc = StubService(delay=0.25)
    with _client(service=svc, ask_timeout_seconds=0.02) as c:
        _assert_error(c.post(_ASK, json={"question": "难产有哪些症状"}),
                      ErrorCode.GATEWAY_TIMEOUT, 504, generic=True)


# ---------------- 健康检查反映依赖状态 ----------------

@pytest.mark.parametrize("flags,expected", [
    ({"knowledge_graph": True, "documents": True, "llm": True, "cache": True}, "ok"),
    ({"knowledge_graph": True, "documents": False, "llm": True, "cache": False}, "degraded"),
    ({"knowledge_graph": False, "documents": False, "llm": False, "cache": False}, "unavailable"),
    ({}, "unavailable"),
])
def test_health_reflects_dependency_states(flags, expected):
    svc = StubService(health_map=flags)
    with _client(service=svc) as c:
        r = c.get(_HEALTH)
        assert r.status_code == 200
        body = r.json()
        assert set(body) == {"status", "service", "env", "dependencies", "request_id"}
        assert body["status"] == expected
        assert body["dependencies"] == flags
        assert body["request_id"] == r.headers[REQUEST_ID_HEADER]
        for term in _LEAK_TERMS:
            assert term not in r.text


def test_health_uses_real_service_ping_from_overrides():
    ports = _stub_ports()
    ports["cache"].ping.return_value = False
    svc = build_service(overrides=ports)
    with _client(service=svc) as c:
        body = c.get(_HEALTH).json()
        assert body["status"] == "degraded"
        assert body["dependencies"]["cache"] is False
        assert body["dependencies"]["knowledge_graph"] is True


# ---------------- 限流 ----------------

def test_rate_limit_returns_unified_429_with_retry_after():
    svc = StubService()
    app = create_app(
        service=svc, enable_rate_limit=True,
        rate_limit_max_requests=2, rate_limit_window_seconds=60.0,
    )
    with TestClient(app, raise_server_exceptions=False) as c:
        assert c.post(_ASK, json={"question": "难产有哪些症状"}).status_code == 200
        assert c.post(_ASK, json={"question": "难产有哪些症状"}).status_code == 200
        r = c.post(_ASK, json={"question": "难产有哪些症状"})
        _assert_error(r, ErrorCode.RATE_LIMITED, 429)
        assert int(r.headers["Retry-After"]) > 0
        assert svc.ask_count == 2  # 第 3 次未进入服务


def test_rate_limit_does_not_block_health_or_liveness():
    app = create_app(
        service=StubService(), enable_rate_limit=True,
        rate_limit_max_requests=1, rate_limit_window_seconds=60.0,
    )
    with TestClient(app, raise_server_exceptions=False) as c:
        assert c.post(_ASK, json={"question": "难产有哪些症状"}).status_code == 200
        assert c.get(_HEALTH).status_code == 200
        assert c.get("/health").status_code == 200
        assert c.get("/health").json()["status"] == "ok"


# ---------------- 故障隔离与链路追踪 ----------------

def test_failed_request_does_not_affect_subsequent_requests():
    ports = _stub_ports()
    svc = build_service(overrides=ports)
    app = create_app(service=svc, enable_rate_limit=False)
    with TestClient(app, raise_server_exceptions=False) as c:
        first = c.post(_ASK, json={"question": "难产有哪些症状"})
        assert first.status_code == 200
        # 让下一次调用抛内部异常，再恢复正常
        original = svc.ask

        def flaky(q: str):
            if getattr(flaky, "fired", False) is False:
                flaky.fired = True
                raise RuntimeError(f"临时故障 {_SECRET} {_CONN}")
            return original(q)

        # 实例方法替换属于测试专用打桩，用 setattr 表达可写意图
        setattr(svc, "ask", flaky)
        _assert_error(c.post(_ASK, json={"question": "难产的病因是什么"}),
                      ErrorCode.INTERNAL_ERROR, 500, generic=True)
        setattr(svc, "ask", original)
        assert c.post(_ASK, json={"question": "难产有哪些症状"}).status_code == 200


def test_request_id_is_reused_from_caller_and_consistent():
    with _client(overrides=_stub_ports()) as c:
        r = c.post(_ASK, json={"question": "难产有哪些症状"},
                   headers={REQUEST_ID_HEADER: "e2e-rid-0001"})
        assert r.json()["request_id"] == "e2e-rid-0001"
        assert r.headers[REQUEST_ID_HEADER] == "e2e-rid-0001"

        r2 = c.post(_ASK, json={"question": ""},
                    headers={REQUEST_ID_HEADER: "e2e-rid-0002"})
        assert r2.headers[REQUEST_ID_HEADER] == r2.json()["request_id"] == "e2e-rid-0002"


def test_liveness_probe_does_not_touch_any_dependency():
    """存活探针不得构造服务（懒装配），也不得发起任何外部调用。"""
    app = create_app(enable_rate_limit=False)
    with TestClient(app) as c:
        r = c.get("/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"
        assert app.state.qa_service is None

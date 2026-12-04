"""批 2c 硬化回归：L-1 / L-7 / L-8 / L-9 / N-1 / N-2 / N-3。

全部为纯单元测试：使用替身与懒连接对象，不连 Neo4j / Milvus / Redis / LLM。
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from config.settings import Settings
from contexts.medical_qa.infrastructure.cypher_templates import CYPHER_TEMPLATES
from contexts.medical_qa.infrastructure.errors import ServiceUnavailableError, UnsafeQueryError
from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient
from contexts.medical_qa.infrastructure.redis_cache import decode_answer
from contexts.medical_qa.interfaces.app import create_app

pytestmark = pytest.mark.unit


# ---------------- L-1：health 不产生 5xx ----------------

def test_health_degrades_instead_of_500_when_probe_raises() -> None:
    stub = MagicMock()
    stub.health.side_effect = RuntimeError("probe exploded")
    client = TestClient(create_app(service=stub, enable_rate_limit=False))

    response = client.get("/api/v1/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "unavailable"
    assert body["dependencies"] == {
        "knowledge_graph": False, "documents": False, "llm": False, "cache": False,
    }
    assert "probe exploded" not in response.text


# ---------------- L-7：空文本缓存视为未命中 ----------------

def test_empty_cached_text_is_treated_as_miss() -> None:
    assert decode_answer('{"text":"   ","status":"ok"}') is None
    assert decode_answer('{"text":"","status":"ok"}') is None
    assert decode_answer('{"text":"有效回答","status":"ok"}') is not None


# ---------------- L-8：模板完整性守护不依赖 assert ----------------

def test_cypher_templates_guard_uses_raise_not_assert() -> None:
    import inspect

    source = inspect.getsource(__import__(
        "contexts.medical_qa.infrastructure.cypher_templates", fromlist=["x"]
    ))
    assert "assert FIXED_TEMPLATE_TYPES" not in source
    assert "raise RuntimeError" in source
    assert len(CYPHER_TEMPLATES) == 18


# ---------------- L-9：写语句黑名单补漏 ----------------

@pytest.mark.parametrize(
    "cypher",
    [
        "SET n.name = 'x'",
        "SET n += {age: 1}",
        "CALL {CREATE (n) RETURN n}",
        "MATCH (n) DETACH DELETE n",
    ],
)
def test_write_cypher_is_rejected(cypher: str) -> None:
    with pytest.raises(UnsafeQueryError):
        Neo4jReadOnlyClient.assert_read_only(cypher)


def test_read_only_cypher_passes() -> None:
    Neo4jReadOnlyClient.assert_read_only("MATCH (d:Disease {name: $name}) RETURN d.cause")


# ---------------- N-1：懒装配透传 app.state.settings ----------------

def test_lazy_build_receives_app_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from contexts.medical_qa import composition
    from contexts.medical_qa.interfaces import dependencies as deps_mod

    captured: dict[str, object] = {}

    def _fake_build(settings=None, *, overrides=None, fallback=None):
        captured["settings"] = settings
        return object()

    monkeypatch.setattr(composition, "build_service", _fake_build)

    custom = Settings(_env_file=None, NEO4J_URI="bolt://127.0.0.1:9999")  # type: ignore[call-arg]
    app = create_app(settings=custom, enable_rate_limit=False)
    request = MagicMock()
    request.app = app

    deps_mod.get_qa_service(request)

    assert captured["settings"] is custom, "懒装配必须使用应用级 settings"


# ---------------- N-2：NFKC 膨胀按 INVALID_REQUEST 处理 ----------------

def test_nfkc_expanded_question_returns_invalid_request() -> None:
    stub = MagicMock()
    client = TestClient(create_app(service=stub, enable_rate_limit=False))

    response = client.post("/api/v1/ask", json={"question": "㍿" * 200})

    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_REQUEST"
    stub.ask.assert_not_called()


def test_normal_length_question_passes_validation() -> None:
    from contexts.medical_qa.interfaces.schemas import AskRequest

    request = AskRequest(question="  感冒有哪些症状？  ")

    # 只校验、不改写：返回值仍是 strip 后的原文（保持缓存键与用户可见内容不变）
    assert request.question == "感冒有哪些症状？"


# ---------------- N-3：装配失败映射为 503 而不是 500 ----------------

def test_build_failure_maps_to_503(monkeypatch: pytest.MonkeyPatch) -> None:
    from contexts.medical_qa.interfaces import dependencies as deps_mod

    def _boom(_app):
        raise ServiceUnavailableError("依赖不可用")

    monkeypatch.setattr(deps_mod, "ensure_service", _boom)

    client = TestClient(create_app(enable_rate_limit=False))
    response = client.post("/api/v1/ask", json={"question": "感冒有哪些症状？"})

    assert response.status_code == 503
    body = response.json()
    assert set(body) == {"code", "message", "request_id"}
    assert "依赖不可用" not in body["message"]

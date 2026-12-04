"""P0 多轮会话的接口契约（A2 / A5 / A10 / A11 + 会话路由）。

不变量（v3 §10）：
- 请求体只多一个**可选** ``session_id``；响应体字段集**不变**（9 个）；
- 会话信息只走响应头 ``X-Session-Id`` / ``X-Resolved-Question``（后者 percent-encode，
  因为 HTTP 头是 latin-1，中文直出会 500）；
- 记忆未启用时：``session_id`` 被忽略、不回显，``/sessions`` 返回 404。
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from config.settings import get_settings
from contexts.medical_qa.composition import build_service
from contexts.medical_qa.domain.enums import (
    EntityType,
    ReliabilityLevel,
    SourceType,
)
from contexts.medical_qa.domain.value_objects import Evidence, HealthEntity
from contexts.medical_qa.infrastructure.conversation_memory import SqliteConversationMemory
from contexts.medical_qa.interfaces.app import create_app
from contexts.medical_qa.interfaces.schemas import ErrorCode

pytestmark = pytest.mark.e2e

_CFG = get_settings()
_PREFIX = _CFG.api_prefix
_ASK = f"{_PREFIX}/ask"
_SESSIONS = f"{_PREFIX}/sessions"
_BODY_FIELDS = {
    "answer",
    "status",
    "reliability",
    "notices",
    "query_type",
    "evidence_count",
    "sources",
    "degraded",
    "request_id",
}
_NAMES: tuple[tuple[str, EntityType], ...] = (
    ("非勺型高血压", EntityType.DISEASE),
    ("高血压", EntityType.DISEASE),
    ("糖尿病", EntityType.DISEASE),
)


class _Hints:
    def resolve(self, question) -> tuple[HealthEntity, ...]:
        text = getattr(question, "text", str(question))
        return tuple(HealthEntity(name, kind) for name, kind in _NAMES if name in text)


def _ports() -> dict[str, Any]:
    kg = MagicMock()
    kg.query.side_effect = lambda intent, limit=10: [
        Evidence(
            content=f"{intent.subject.name or '未知'}的图谱事实",
            source_type=SourceType.KNOWLEDGE_GRAPH,
            source_name="知识图谱/测试",
            locator="has_relation",
            score=1.0,
            metadata={"entity": intent.subject.name},
        )
    ]
    kg.ping.return_value = True

    docs = MagicMock()
    docs.search.side_effect = lambda query, top_k=5: [
        Evidence(
            content=f"{query}相关文献摘录",
            source_type=SourceType.MEDICAL_DOCUMENT,
            source_name="测试文献.pdf",
            locator="第1页/块1",
            score=0.5,
        )
    ]
    docs.ping.return_value = True

    llm = MagicMock()
    llm.chat.return_value = "测试回答正文。"
    llm.ping.return_value = True

    cache = MagicMock()
    cache.get.return_value = None
    cache.ping.return_value = True

    reliability = MagicMock()
    reliability.check.return_value = ReliabilityLevel.SUPPORTED

    fallback = MagicMock()
    fallback.recognize.return_value = None

    return {
        "kg": kg,
        "documents": docs,
        "llm": llm,
        "cache": cache,
        "reliability": reliability,
        "intent_fallback": fallback,
        "entity_hints": _Hints(),
        "kb_version_provider": lambda: "e2e-kb",
    }


def _client(*, memory=None, expose: bool = False) -> TestClient:
    settings = _CFG.model_copy(update={"app_env": "test", "memory_expose_rewrite": expose})
    overrides = _ports()
    if memory is not None:
        overrides["memory"] = memory
    service = build_service(settings=settings, overrides=overrides)
    app = create_app(settings=settings, service=service, enable_rate_limit=False)
    return TestClient(app)


@pytest.fixture()
def memory(tmp_path):
    store = SqliteConversationMemory(tmp_path / "conversation.db")
    yield store
    store.close()


SID = "e2e-session-0001"


# ---------------- 兼容性：响应体字段集不变 ----------------


def test_response_body_fields_unchanged_with_session(memory) -> None:
    with _client(memory=memory) as client:
        response = client.post(_ASK, json={"question": "高血压不能吃什么？", "session_id": SID})
    assert response.status_code == 200, response.text
    assert set(response.json()) == _BODY_FIELDS
    assert response.headers["X-Session-Id"] == SID


def test_response_body_fields_unchanged_without_session(memory) -> None:
    with _client(memory=memory) as client:
        response = client.post(_ASK, json={"question": "高血压不能吃什么？"})
    assert response.status_code == 200
    assert set(response.json()) == _BODY_FIELDS
    assert "X-Session-Id" not in response.headers


# ---------------- A2：两轮之后改写生效 ----------------


def test_second_turn_keeps_subject_and_answers(memory) -> None:
    with _client(memory=memory, expose=True) as client:
        first = client.post(_ASK, json={"question": "非勺型高血压和尿酸有什么关系？", "session_id": SID})
        second = client.post(_ASK, json={"question": "那它和睡眠呢？", "session_id": SID})

    assert first.status_code == 200 and second.status_code == 200
    assert second.json()["status"] != "no_result"
    from urllib.parse import unquote

    assert "非勺型高血压" in unquote(second.headers["X-Resolved-Question"])


# ---------------- A3 / A3b / A3c：切主体、继承意图、信息面不继承 ----------------


def test_bare_new_entity_inherits_drug_intent(memory) -> None:
    """A3：『高血压吃什么药 → 那糖尿病呢』必须继承 disease_drugs。"""
    with _client(memory=memory) as client:
        first = client.post(_ASK, json={"question": "高血压吃什么药？", "session_id": SID})
        second = client.post(_ASK, json={"question": "那糖尿病呢？", "session_id": SID})
    assert first.json()["query_type"] == "disease_drugs"
    body = second.json()
    assert body["query_type"] == "disease_drugs", "省略句应继承上一轮固定意图"
    assert body["status"] != "no_result"
    assert "X-Session-Id" in second.headers


def test_unknown_new_entity_is_not_overwritten(memory) -> None:
    """A3b：库外主体（新冠）不改写，也不能被上一轮的『高血压』顶替。"""
    with _client(memory=memory, expose=True) as client:
        client.post(_ASK, json={"question": "高血压吃什么药？", "session_id": SID})
        second = client.post(_ASK, json={"question": "那新冠呢？", "session_id": SID})
    assert second.status_code == 200
    assert "X-Resolved-Question" not in second.headers, "未改写不应回显改写结果"
    assert second.json()["status"] != "service_unavailable"


def test_facet_question_does_not_inherit_drug_intent(memory) -> None:
    """A3c：信息面词由自身决定意图，不得继承上一轮的 disease_drugs。"""
    with _client(memory=memory) as client:
        client.post(_ASK, json={"question": "高血压吃什么药？", "session_id": SID})
        second = client.post(_ASK, json={"question": "那饮食呢？", "session_id": SID})
    query_type = second.json()["query_type"]
    assert query_type in {"disease_avoid_food", "disease_recommended_food"}
    assert query_type != "disease_drugs"


# ---------------- A8：跨会话隔离 ----------------


def test_sessions_do_not_leak_history(memory) -> None:
    with _client(memory=memory, expose=True) as client:
        client.post(_ASK, json={"question": "非勺型高血压和尿酸有什么关系？", "session_id": "session-aaa-0001"})
        other = client.post(_ASK, json={"question": "那它和睡眠呢？", "session_id": "session-bbb-0002"})
    assert other.status_code == 200
    assert "X-Resolved-Question" not in other.headers, "B 会话没有历史，不应改写"


# ---------------- A5：非法 session_id → 400 ----------------


@pytest.mark.parametrize("session_id", ["short", "带中文的会话", "a" * 65, "bad id!"])
def test_invalid_session_id_is_rejected(memory, session_id: str) -> None:
    with _client(memory=memory) as client:
        response = client.post(_ASK, json={"question": "高血压不能吃什么？", "session_id": session_id})
    assert response.status_code == 400
    assert response.json()["code"] == ErrorCode.INVALID_REQUEST.value


# ---------------- A10 / A11：debug 头开关 ----------------


def test_resolved_header_absent_when_disabled(memory) -> None:
    with _client(memory=memory, expose=False) as client:
        client.post(_ASK, json={"question": "非勺型高血压和尿酸有什么关系？", "session_id": SID})
        response = client.post(_ASK, json={"question": "那它和睡眠呢？", "session_id": SID})
    assert response.status_code == 200
    assert "X-Resolved-Question" not in response.headers


def test_no_session_header_when_memory_disabled() -> None:
    """A11：记忆未装配时，传入 session_id 也按单轮处理且不回显。"""
    with _client(memory=None, expose=True) as client:
        response = client.post(_ASK, json={"question": "高血压不能吃什么？", "session_id": SID})
    assert response.status_code == 200
    assert "X-Session-Id" not in response.headers
    assert "X-Resolved-Question" not in response.headers


def test_session_disabled_matches_plain_single_turn() -> None:
    with _client(memory=None) as plain:
        base = plain.post(_ASK, json={"question": "高血压不能吃什么？"})
    with _client(memory=None) as client:
        with_session = client.post(_ASK, json={"question": "高血压不能吃什么？", "session_id": SID})
    assert base.status_code == with_session.status_code == 200
    assert set(base.json()) == set(with_session.json()) == _BODY_FIELDS


# ---------------- 会话路由 ----------------


def test_create_and_delete_session(memory) -> None:
    with _client(memory=memory) as client:
        created = client.post(_SESSIONS)
        assert created.status_code == 200
        session_id = created.json()["session_id"]
        assert len(session_id) == 32 and session_id.isalnum()

        client.post(_ASK, json={"question": "高血压不能吃什么？", "session_id": session_id})
        assert memory.load(session_id).turns, "问答后应留下记忆"

        deleted = client.delete(f"{_SESSIONS}/{session_id}")
        assert deleted.status_code == 204
        assert memory.load(session_id).is_empty is True

        again = client.delete(f"{_SESSIONS}/{session_id}")
        assert again.status_code == 204, "删除必须幂等"


def test_session_routes_404_when_memory_disabled() -> None:
    with _client(memory=None) as client:
        assert client.post(_SESSIONS).status_code == 404
        assert client.delete(f"{_SESSIONS}/{SID}").status_code == 404

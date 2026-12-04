"""A10：``X-Resolved-Question`` 必须是 percent-encode 的 ASCII。

HTTP 头按 latin-1 编码，中文直接塞进响应头会抛 ``UnicodeEncodeError`` → 500。
本文件只验这一件事，避免和会话语义测试混在一起。
"""

from __future__ import annotations

from urllib.parse import quote, unquote

import pytest
from fastapi.testclient import TestClient

from config.settings import get_settings
from contexts.medical_qa.composition import build_service
from contexts.medical_qa.infrastructure.conversation_memory import SqliteConversationMemory
from contexts.medical_qa.interfaces.app import create_app
from tests.e2e.test_multiturn_api import _ports

pytestmark = pytest.mark.e2e

_CFG = get_settings()
_ASK = f"{_CFG.api_prefix}/ask"
SID = "encoding-session-01"


@pytest.fixture()
def client(tmp_path):
    settings = _CFG.model_copy(update={"app_env": "test", "memory_expose_rewrite": True})
    memory = SqliteConversationMemory(tmp_path / "conversation.db")
    overrides = _ports()
    overrides["memory"] = memory
    service = build_service(settings=settings, overrides=overrides)
    with TestClient(create_app(settings=settings, service=service, enable_rate_limit=False)) as c:
        yield c
    memory.close()


def test_resolved_header_is_percent_encoded_ascii(client) -> None:
    client.post(_ASK, json={"question": "非勺型高血压和尿酸有什么关系？", "session_id": SID})
    response = client.post(_ASK, json={"question": "那它和睡眠呢？", "session_id": SID})

    assert response.status_code == 200, "中文响应头不得导致 500"
    raw = response.headers["X-Resolved-Question"]
    assert raw.isascii(), raw
    assert quote("非勺型高血压", safe="") in raw or "%" in raw
    assert "非勺型高血压" in unquote(raw)


def test_resolved_header_matches_rule_rewrite(client) -> None:
    client.post(_ASK, json={"question": "高血压不能吃什么？", "session_id": SID})
    response = client.post(_ASK, json={"question": "那饮食呢？", "session_id": SID})
    resolved = unquote(response.headers["X-Resolved-Question"])
    assert "高血压" in resolved and "饮食" in resolved

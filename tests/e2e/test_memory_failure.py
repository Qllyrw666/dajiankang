"""A4：会话记忆库不可用时，问答仍然 200 且不降级（记忆可丢，主链路不能挂）。

覆盖三种故障形态：读失败、写失败、清除失败。要求：
- 响应 200、``degraded=false``、``status`` 与无记忆时一致；
- 不清空答案、不返回 503、不泄露异常细节。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from config.settings import get_settings
from contexts.medical_qa.composition import build_service
from contexts.medical_qa.interfaces.app import create_app
from tests.e2e.test_multiturn_api import _BODY_FIELDS, SID, _ports

pytestmark = pytest.mark.e2e

_CFG = get_settings()
_ASK = f"{_CFG.api_prefix}/ask"
_SESSIONS = f"{_CFG.api_prefix}/sessions"


class _Broken:
    def load(self, session_id, limit=3):
        raise RuntimeError("sqlite is gone")

    def append_turn(self, session_id, turn):
        raise RuntimeError("disk full")

    def update_working(self, session_id, subject, last_intent):
        raise RuntimeError("disk full")

    def clear(self, session_id):
        raise RuntimeError("readonly")

    def ping(self):
        return False


def _client(memory) -> TestClient:
    settings = _CFG.model_copy(update={"app_env": "test"})
    overrides = _ports()
    overrides["memory"] = memory
    service = build_service(settings=settings, overrides=overrides)
    return TestClient(create_app(settings=settings, service=service, enable_rate_limit=False))


def test_ask_survives_broken_memory() -> None:
    with _client(_Broken()) as client:
        response = client.post(_ASK, json={"question": "高血压不能吃什么？", "session_id": SID})
    assert response.status_code == 200
    body = response.json()
    assert set(body) == _BODY_FIELDS
    assert body["degraded"] is False, "记忆故障不是问答降级"
    assert body["answer"].strip()
    assert "sqlite" not in body["answer"] and "disk full" not in body["answer"]


def test_second_turn_survives_broken_memory() -> None:
    with _client(_Broken()) as client:
        client.post(_ASK, json={"question": "高血压不能吃什么？", "session_id": SID})
        response = client.post(_ASK, json={"question": "那它呢？", "session_id": SID})
    assert response.status_code == 200
    assert response.json()["status"] != "service_unavailable"


def test_delete_session_survives_clear_failure() -> None:
    with _client(_Broken()) as client:
        response = client.delete(f"{_SESSIONS}/{SID}")
    assert response.status_code == 204, "清除失败不应对客户端 5xx"

"""D-R1：/api/v1/health 外层超时兜底（依赖探测卡住时仍然快速返回 200）。"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from config.settings import get_settings
from contexts.medical_qa.interfaces.app import create_app

pytestmark = pytest.mark.e2e


class _SlowHealthService:
    """health 卡住的替身服务；ask 不应被调用。"""

    def health(self) -> dict[str, bool]:
        time.sleep(1.0)
        return {"knowledge_graph": True, "documents": True, "llm": True, "cache": True}

    def ask(self, question: str):  # noqa: ANN201
        raise AssertionError("本用例不应调用 ask")


def test_health_route_falls_back_when_probe_hangs() -> None:
    settings = get_settings().model_copy(update={"health_total_timeout_seconds": 0.1})
    app = create_app(settings=settings, service=_SlowHealthService(), enable_rate_limit=False)
    client = TestClient(app)

    started = time.perf_counter()
    response = client.get("/api/v1/health")
    elapsed = time.perf_counter() - started

    assert response.status_code == 200
    body = response.json()
    assert elapsed < 0.9, f"health 未被外层超时约束，耗时 {elapsed:.2f}s"
    assert body["status"] == "unavailable"
    assert body["dependencies"] == {
        "knowledge_graph": False,
        "documents": False,
        "llm": False,
        "cache": False,
    }

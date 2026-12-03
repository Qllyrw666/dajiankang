"""D-R1：健康探测（并行 + 超时 + 单槽）与 LLM ping 短超时回归用例。"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from config.settings import get_settings
from contexts.medical_qa.application.graph import QAService
from contexts.medical_qa.application.health_probe import active_slots, probe_all
from contexts.medical_qa.infrastructure import llm as llm_module
from contexts.medical_qa.infrastructure.llm import OpenAILlmAdapter

pytestmark = pytest.mark.unit


def test_probe_all_runs_dependencies_in_parallel() -> None:
    """四个 0.3s 的 ping 并行执行，总耗时明显小于串行 1.2s。"""

    def slow() -> bool:
        time.sleep(0.3)
        return True

    checks = {f"parallel-{i}": slow for i in range(4)}
    started = time.perf_counter()
    result = probe_all(checks, 2.0)
    elapsed = time.perf_counter() - started

    assert all(result.values())
    assert elapsed < 0.9, f"探测未并行，耗时 {elapsed:.2f}s"


def test_slow_dependency_times_out_others_unaffected() -> None:
    def stuck() -> bool:
        time.sleep(1.5)
        return True

    started = time.perf_counter()
    result = probe_all({"timeout-slow": stuck, "timeout-fast": lambda: True}, 0.2)
    elapsed = time.perf_counter() - started

    assert result["timeout-slow"] is False
    assert result["timeout-fast"] is True
    assert elapsed < 0.8, f"单项超时未生效，耗时 {elapsed:.2f}s"


def test_total_budget_is_shared_across_dependencies() -> None:
    """多个慢依赖共享同一截止时间：总耗时不应被放大成 N×timeout。"""

    def slow() -> bool:
        time.sleep(1.5)
        return True

    started = time.perf_counter()
    result = probe_all({"shared-a": slow, "shared-b": slow, "shared-c": slow}, 0.2)
    elapsed = time.perf_counter() - started

    assert result == {"shared-a": False, "shared-b": False, "shared-c": False}
    assert elapsed < 0.7, f"总预算未共享，耗时 {elapsed:.2f}s"


def test_exception_is_reported_as_false() -> None:
    def boom() -> bool:
        raise RuntimeError("ping failed")

    assert probe_all({"exc-dep": boom}, 0.5)["exc-dep"] is False


def test_busy_slot_returns_false_without_starting_new_thread() -> None:
    """同一依赖上一轮探测未结束时，不新建线程、直接判不可用（防线程累积）。"""
    release = threading.Event()

    def stuck() -> bool:
        release.wait(3)
        return True

    background = threading.Thread(target=lambda: probe_all({"busy-dep": stuck}, 5.0))
    background.start()
    time.sleep(0.15)

    second = probe_all({"busy-dep": lambda: True}, 1.0)

    assert second["busy-dep"] is False
    assert active_slots().get("busy-dep") is True, "槽位应仍被第一轮占用"

    release.set()
    background.join(5)


def test_llm_ping_uses_dedicated_short_timeout(monkeypatch) -> None:
    """LLM ping 走专用短超时客户端，不继承主链路的 llm_timeout_seconds。"""
    captured: dict = {}

    class FakeChat:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def invoke(self, messages):  # noqa: ANN001
            return SimpleNamespace(content="ok")

    monkeypatch.setattr(llm_module, "ChatOpenAI", FakeChat)
    settings = get_settings()
    adapter = OpenAILlmAdapter(settings)

    assert adapter.ping() is True
    assert captured["timeout"] == settings.health_llm_ping_timeout_seconds
    assert captured["timeout"] < settings.llm_timeout_seconds


def test_service_health_is_bounded_by_ping_timeout() -> None:
    """QAService.health() 在依赖 ping 卡住时也应在超时内返回。"""

    def slow_ping() -> bool:
        time.sleep(2.0)
        return True

    deps = MagicMock()
    deps.kg.ping = slow_ping
    deps.documents.ping = lambda: True
    deps.llm.ping = lambda: True
    deps.cache.ping = lambda: True
    deps.health_ping_timeout_seconds = 0.2

    started = time.perf_counter()
    flags = QAService(deps).health()
    elapsed = time.perf_counter() - started

    assert flags == {"knowledge_graph": False, "documents": True, "llm": True, "cache": True}
    assert elapsed < 0.9, f"health 未受超时约束，耗时 {elapsed:.2f}s"

"""S7 批次 7.3 单测：在线冒烟的预算约束与 SKIP 语义（不产生真实调用）。

真实 DeepSeek 调用只在手动执行 `py -3.12 eval/run_online_smoke.py` 时发生，
pytest 全量回归不得触发任何外部请求。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import SecretStr

import eval.run_online_smoke as smoke
from eval.run_online_smoke import CountingLlm, OnlineResult, _render

pytestmark = pytest.mark.unit


class _StubInner:
    def __init__(self) -> None:
        self.calls = 0

    def chat(self, system: str, user: str) -> str:
        self.calls += 1
        return "回答"

    def ping(self) -> bool:
        return True


def test_counting_llm_enforces_hard_budget() -> None:
    inner = _StubInner()
    llm = CountingLlm(inner, limit=1)
    assert llm.chat("s", "u") == "回答"
    assert llm.calls == 1
    with pytest.raises(smoke.LlmCallBudgetExceeded):
        llm.chat("s", "u")
    assert inner.calls == 1


def test_counting_llm_ping_does_not_consume_budget() -> None:
    llm = CountingLlm(_StubInner(), limit=0)
    assert llm.ping() is True
    assert llm.calls == 0


def test_missing_api_key_skips_with_exit_code_2(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        smoke,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=SecretStr(""), llm_model="deepseek-flash"),
    )
    assert smoke.main(["--no-write"]) == 2
    assert "SKIP" in capsys.readouterr().out


def test_render_marks_result_and_hides_internals() -> None:
    result = OnlineResult(
        case_id="G1",
        question="难产有哪些症状？",
        purpose="固定问答",
        status="ok",
        reliability="supported",
        sources=["knowledge_graph"],
        evidence_count=2,
        llm_calls=1,
        elapsed_seconds=1.23,
        passed=True,
        failures=[],
        excerpt="资料显示：常见症状包括……",
    )
    text = _render([result], max_calls=2, model="deepseek-flash", kb_version="abc123")
    assert "PASS" in text and "1/1 通过" in text
    assert "G1" in text and "deepseek-flash" in text
    for forbidden in ("sk-", "NEO4J_PASSWORD", "Traceback"):
        assert forbidden not in text

"""W1 组合能力评测基础设施的契约测试。

覆盖 5 项基础设施 + 1 条安全约束：
1. ``rubric``：声明三档判定（specific / generic / missing）与版本戳；
2. ``InMemoryMemory``：多轮读写、清空、故障静默；
3. ``recorder``：录制/回放 + **rubric 版本不一致必须报错**；
4. ``cases``：jsonl 加载与校验（非法用例不得静默通过）；
5. 组合根：``kg_subgraph`` / ``documents_multi`` 可注入（离线跑叠加用例的前提）；
6. trace 白名单：默认不出现、双开关 + 环境门控、键集合固定。
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from config.settings import Settings
from contexts.medical_qa.application.conversation import ConversationTurn
from contexts.medical_qa.application.trace_view import TRACE_KEYS
from contexts.medical_qa.composition import build_dependencies
from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.domain.enums import QueryType, ReliabilityLevel
from contexts.medical_qa.domain.value_objects import HealthEntity, Intent
from contexts.medical_qa.interfaces.app import create_app
from eval.combo.cases import ComboCase, load_cases, validate_cases
from eval.combo.memory import InMemoryMemory
from eval.combo.recorder import Recorder, load_records
from eval.combo.rubric import (
    RUBRIC_VERSION,
    classify_declaration,
    declared_aspects,
    rubric_stamp,
)

pytestmark = pytest.mark.unit


# ---------------- rubric ----------------
def test_declaration_specific_requires_anchor() -> None:
    text = "现有资料未收录「感冒」的用药信息。"
    assert classify_declaration(text, aspect="drugs", subject="感冒") == "specific"
    # 同一句话但问的是检查：既无检查方面词，也无主体词 → 声明退化
    assert classify_declaration(text, aspect="checks") == "generic"


def test_generic_disclaimer_alone_is_not_a_declaration() -> None:
    assert classify_declaration("本回答仅供参考。", aspect="drugs") == "missing"
    assert classify_declaration("资料不足，请咨询医生。", aspect="drugs") == "missing"


def test_declared_aspects_extracts_named_aspects() -> None:
    text = "并发症已给出；现有资料未收录该病的用药信息，也无法给出检查建议。"
    found = declared_aspects(text)
    assert "drugs" in found
    assert "checks" in found


def test_rubric_stamp_carries_version() -> None:
    stamp = rubric_stamp()
    assert stamp["rubric_version"] == RUBRIC_VERSION
    assert stamp["veto_rules"]


# ---------------- memory ----------------
def test_in_memory_memory_roundtrip_and_reset() -> None:
    memory = InMemoryMemory(max_turns=3)
    turn = ConversationTurn(question="感冒吃什么药？", answer="…", status="ok")
    memory.append_turn("s1", turn)
    memory.update_working("s1", HealthEntity("感冒"), {"query_type": "disease_drugs"})

    context = memory.load("s1")
    assert context.turns and context.turns[-1].question == "感冒吃什么药？"
    assert context.subject is not None and context.subject.name == "感冒"

    memory.clear("s1")
    assert memory.load("s1").is_empty
    assert memory.sessions() == ()


def test_in_memory_memory_failure_is_silent() -> None:
    memory = InMemoryMemory()
    memory.fail = True
    memory.append_turn("s1", ConversationTurn(question="x"))
    assert memory.load("s1").is_empty
    assert memory.ping() is False


# ---------------- recorder ----------------
def _answer() -> Answer:
    return Answer.success(
        "感冒的常用药有对乙酰氨基酚。",
        query_type=QueryType.DISEASE_DRUGS,
        reliability=ReliabilityLevel.SUPPORTED,
    )


def test_recorder_roundtrip_and_stamp(tmp_path) -> None:
    from eval.combo.recorder import TurnRecord

    record = TurnRecord.from_answer(
        case_id="A1",
        turn_index=1,
        question="感冒吃什么药",
        session_id=None,
        answer=_answer(),
        trace={"query_type": "disease_drugs", "secret_key": "must-not-be-saved"},
    )
    path = Recorder(tmp_path / "run.jsonl").save([record])
    header, loaded = load_records(path)

    assert header["rubric_version"] == RUBRIC_VERSION
    assert len(loaded) == 1
    assert loaded[0].case_id == "A1"
    # 白名单：非契约键不得落盘
    assert "secret_key" not in loaded[0].trace


def test_recorder_rejects_version_mismatch(tmp_path) -> None:
    from eval.combo.recorder import TurnRecord

    path = Recorder(tmp_path / "run.jsonl").save(
        [TurnRecord.from_answer(case_id="A1", turn_index=1, question="q", session_id=None, answer=_answer())]
    )
    lines = path.read_text(encoding="utf-8").splitlines()
    header = json.loads(lines[0])
    header["rubric_version"] = RUBRIC_VERSION + 1
    lines[0] = json.dumps(header, ensure_ascii=False)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="版本不一致"):
        load_records(path)


# ---------------- cases ----------------
def test_cases_load_and_validate(tmp_path) -> None:
    path = tmp_path / "combo.jsonl"
    rows = [
        {"id": "A1", "group": "A", "level": 2, "turns": ["感冒有哪些症状？要吃什么药？"],
         "expected_points": ["发热", "对乙酰氨基酚"], "aspects": ["drugs", "symptoms"]},
        {"id": "C1", "group": "C", "level": 3, "turns": ["我没什么食欲", "头还有点晕"],
         "expected_points": ["头晕"]},
    ]
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")

    cases = load_cases(path)
    assert [c.id for c in cases] == ["A1", "C1"]
    assert cases[0].sub_question_count == 2
    assert validate_cases(cases) == []


def test_cases_validation_catches_bad_definitions() -> None:
    bad = [
        ComboCase(id="X1", group="Z", level=1, turns=("q",), expected_points=()),
        ComboCase(id="X1", group="A", level=5, turns=("q",), expected_points=("a",)),
        ComboCase(id="X2", group="A", level=3, turns=("单问句",), expected_points=("a",)),
    ]
    problems = validate_cases(bad)
    assert any("group 非法" in p for p in problems)
    assert any("level 必须" in p for p in problems)
    assert any("id 重复" in p for p in problems)
    assert any("L3+" in p for p in problems)


# ---------------- composition: 可注入增强端口 ----------------
class _StubPort:
    def __init__(self, name: str) -> None:
        self.name = name


def test_composition_allows_injecting_enhanced_ports() -> None:
    kg, subgraph, multi = _StubPort("kg"), _StubPort("subgraph"), _StubPort("multi")
    deps = build_dependencies(
        overrides={
            "kg": kg,
            "kg_subgraph": subgraph,
            "documents_multi": multi,
            "documents": _StubPort("documents"),
            "llm": _StubPort("llm"),
            "cache": _StubPort("cache"),
            "intent_fallback": _StubPort("intent"),
            "entity_hints": _StubPort("hints"),
        }
    )
    assert deps.kg_subgraph is subgraph
    assert deps.documents_multi is multi
    deps.close()


def test_composition_keeps_old_behaviour_without_injection() -> None:
    deps = build_dependencies(
        overrides={
            "kg": _StubPort("kg"),
            "documents": _StubPort("documents"),
            "llm": _StubPort("llm"),
            "cache": _StubPort("cache"),
            "intent_fallback": _StubPort("intent"),
            "entity_hints": _StubPort("hints"),
        }
    )
    # 有 kg 覆盖且未显式注入 → 保持旧行为（不构造子图）
    assert deps.kg_subgraph is None
    assert deps.documents_multi is None
    deps.close()


# ---------------- trace 白名单 ----------------
class _TraceStub:
    def ask(self, question: str, session_id=None, *, trace=None):  # noqa: ANN001
        if trace is not None:
            trace["debug"] = {
                "query_type": "disease_drugs",
                "internal_flags": ["aspect:drugs"],
                "evidence_facets": ["drugs"],
                "new_subject": False,
                "bare_new_subject": False,
                "leaked": "should-be-filtered-by-view",
            }
        return _answer()

    def health(self) -> dict[str, bool]:
        return {"knowledge_graph": True, "documents": True, "llm": True, "cache": True}


def _client(settings: Settings) -> TestClient:
    app = create_app(settings=settings, service=_TraceStub(), enable_rate_limit=False)
    return TestClient(app, raise_server_exceptions=False)


def test_trace_hidden_by_default() -> None:
    cfg = Settings(app_env="test", enable_trace_expose=True)
    with _client(cfg) as client:
        body = client.post(f"{cfg.api_prefix}/ask", json={"question": "感冒吃什么药"}).json()
    assert "trace" not in body


def test_trace_visible_only_with_both_switches() -> None:
    cfg = Settings(app_env="test", enable_trace_expose=True)
    with _client(cfg) as client:
        body = client.post(
            f"{cfg.api_prefix}/ask?include_trace=1", json={"question": "感冒吃什么药"}
        ).json()

    assert set(body["trace"]) == set(TRACE_KEYS)
    assert body["trace"]["query_type"] == "disease_drugs"


def test_trace_ignored_when_switch_off() -> None:
    cfg = Settings(app_env="test", enable_trace_expose=False)
    with _client(cfg) as client:
        body = client.post(
            f"{cfg.api_prefix}/ask?include_trace=1", json={"question": "感冒吃什么药"}
        ).json()
    assert "trace" not in body


def test_trace_ignored_in_prod() -> None:
    cfg = Settings(app_env="prod", enable_trace_expose=True)
    with _client(cfg) as client:
        body = client.post(
            f"{cfg.api_prefix}/ask?include_trace=1", json={"question": "感冒吃什么药"}
        ).json()
    assert "trace" not in body


def test_meta_exposes_trace_available_boolean_only() -> None:
    cfg = Settings(app_env="test", enable_trace_expose=True)
    with _client(cfg) as client:
        meta = client.get(f"{cfg.api_prefix}/meta").json()
    assert meta["trace_available"] is True
    assert not any("internal_flags" in key for key in meta)

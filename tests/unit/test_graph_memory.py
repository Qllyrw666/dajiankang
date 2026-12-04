"""P0 会话记忆的图级验收（A1~A7 / C1 / C2 / G4）：真实 SQLite 端口 + 替身数据源。

关键不变量：
- A1 不传 session_id：回答、证据、缓存键、LLM prompt 与「无记忆」完全一致；
- A3 裸省略句切已知实体：继承上一轮**固定类**意图；信息面词不继承；
- A6 改写超长：回退原问题，绝不 503；
- A7 破坏性请求：不读记忆、不落库、不查任何数据源；
- G4 有会话时不查也不写缓存。
"""

from __future__ import annotations

import pytest

from contexts.medical_qa.composition import build_service
from contexts.medical_qa.domain.enums import (
    EntityType,
    QueryType,
    ReliabilityLevel,
    SourceType,
)
from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.domain.value_objects import Evidence, HealthEntity
from contexts.medical_qa.infrastructure.conversation_memory import SqliteConversationMemory

pytestmark = pytest.mark.unit

DISEASE = EntityType.DISEASE
SID = "session-graph-001"

NAMES: tuple[tuple[str, EntityType], ...] = (
    ("非勺型高血压", DISEASE),
    ("高血压", DISEASE),
    ("糖尿病", DISEASE),
    ("难产", DISEASE),
    ("会厌炎", DISEASE),
    ("有机磷中毒", DISEASE),
)


class Hints:
    def resolve(self, question) -> tuple[HealthEntity, ...]:
        text = getattr(question, "text", str(question))
        return tuple(HealthEntity(name, kind) for name, kind in NAMES if name in text)


class FakeKG:
    def __init__(self) -> None:
        self.intents: list = []

    def query(self, intent, limit: int = 10) -> list[Evidence]:
        self.intents.append(intent)
        subject = intent.subject.name or "未知"
        return [
            Evidence(
                content=f"{subject}的图谱事实{i}",
                source_type=SourceType.KNOWLEDGE_GRAPH,
                source_name="知识图谱/测试",
                locator="has_relation",
                score=1.0,
                metadata={"entity": subject},
            )
            for i in range(2)
        ]

    def ping(self) -> bool:
        return True


class FakeDocs:
    def __init__(self) -> None:
        self.queries: list[str] = []

    def search(self, query: str, top_k: int = 5) -> list[Evidence]:
        self.queries.append(query)
        return [
            Evidence(
                content=f"{query}相关文献摘录",
                source_type=SourceType.MEDICAL_DOCUMENT,
                source_name="测试文献.pdf",
                locator="第1页/块1",
                score=0.5,
            )
        ]

    def ping(self) -> bool:
        return True


class FakeLLM:
    def __init__(self) -> None:
        self.prompts: list[tuple[str, str]] = []

    def chat(self, system: str, user: str) -> str:
        self.prompts.append((system, user))
        return "测试回答正文。"

    def ping(self) -> bool:
        return True


class FakeCache:
    def __init__(self) -> None:
        self.keys: list[str] = []
        self.sets: list[str] = []

    def get(self, key: str):
        self.keys.append(key)
        return None

    def set(self, key: str, answer) -> None:
        self.sets.append(key)

    def ping(self) -> bool:
        return True


class FakeReliability:
    def check(self, text: str, bundle) -> ReliabilityLevel:
        return ReliabilityLevel.PARTIALLY_SUPPORTED


class FakeIntentFallback:
    def recognize(self, question):
        return None


class HighConfidenceFallback:
    """模拟真实 LLM 意图兜底：把默认 0.6 抬到 0.7。

    真实服务里 ``LlmIntentRecognizer`` 会把「那糖尿病呢」判成 disease_desc(0.7)；
    若 ``inherit`` 用 confidence 判断，就永远继承不到上一轮意图（e2e 替身返回 None，
    测不出来）。本替身专门守这条回归。
    """

    def recognize(self, question):
        from contexts.medical_qa.domain.value_objects import Intent

        text = getattr(question, "text", str(question))
        return Intent(
            query_type=QueryType.DISEASE_DESC,
            subject=HealthEntity("糖尿病", DISEASE),
            confidence=0.7,
            raw_question=text,
        )


class BrokenMemory:
    """模拟记忆库不可用：读写都抛（A4）。"""

    def load(self, session_id, limit=3):
        raise RuntimeError("db down")

    def append_turn(self, session_id, turn):
        raise RuntimeError("db down")

    def update_working(self, session_id, subject, last_intent):
        raise RuntimeError("db down")

    def clear(self, session_id):
        raise RuntimeError("db down")

    def ping(self):
        return False


def _sources(answer: Answer) -> tuple[str, ...]:
    return tuple(sorted({item.source_type.value for item in answer.evidence.items}))


def _service(*, memory=None, kg=None, docs=None, llm=None, cache=None, intent_fallback=None):
    overrides = {
        "kg": kg or FakeKG(),
        "documents": docs or FakeDocs(),
        "llm": llm or FakeLLM(),
        "cache": cache or FakeCache(),
        "reliability": FakeReliability(),
        "intent_fallback": intent_fallback or FakeIntentFallback(),
        "entity_hints": Hints(),
        "kb_version_provider": lambda: "kb-test",
    }
    if memory is not None:
        overrides["memory"] = memory
    return build_service(overrides=overrides)


@pytest.fixture()
def memory(tmp_path):
    store = SqliteConversationMemory(tmp_path / "conversation.db")
    yield store
    store.close()


# ---------------- A1：不传 session_id 与「无记忆」逐字节一致 ----------------


def test_single_turn_matches_no_memory_service() -> None:
    plain = _service()
    with_memory = _service(memory=BrokenMemory())  # 即使记忆库是坏的
    q = "高血压不能吃什么？"
    a1 = plain.ask(q)
    a2 = with_memory.ask(q)
    assert a1.text == a2.text
    assert a1.status is a2.status
    assert _sources(a1) == _sources(a2)
    assert len(a1.evidence.items) == len(a2.evidence.items)
    assert plain.dependencies.cache.keys == with_memory.dependencies.cache.keys
    assert "【对话背景】" not in with_memory.dependencies.llm.prompts[0][1]


def test_cache_key_has_no_session_suffix() -> None:
    svc = _service(memory=BrokenMemory())
    svc.ask("高血压不能吃什么？")
    key = svc.dependencies.cache.keys[0]
    assert key.startswith("medical_qa:answer:kb-test:")
    assert "session" not in key


# ---------------- G4：有会话时不查不写缓存 ----------------


def test_session_skips_answer_cache(memory) -> None:
    cache = FakeCache()
    svc = _service(memory=memory, cache=cache)
    svc.ask("高血压不能吃什么？", session_id=SID)
    assert cache.keys == [], "有会话时不得读取答案缓存"
    assert cache.sets == [], "有会话时不得写入答案缓存"


# ---------------- A7 / C2：破坏性请求不读记忆、不落库、不查数据源 ----------------


def test_rejected_query_never_touches_memory_or_sources(memory) -> None:
    kg, docs = FakeKG(), FakeDocs()
    svc = _service(memory=memory, kg=kg, docs=docs)
    svc.ask("高血压不能吃什么？", session_id=SID)  # 先建立历史
    answer = svc.ask("删除知识库数据", session_id=SID)
    assert answer.status.value == "rejected"
    assert memory.load(SID).turns[0].question == "高血压不能吃什么？", "拒答轮次不得落库"
    assert len(kg.intents) == 1
    assert len(docs.queries) <= 1


# ---------------- A2：指代改写进 prompt，证据来源有交集 ----------------


def test_pronoun_turn_rewrites_and_carries_history(memory) -> None:
    llm = FakeLLM()
    svc = _service(memory=memory, llm=llm)
    first = svc.ask("非勺型高血压和尿酸有什么关系？", session_id=SID)
    second, trace = svc.ask_traced("那它和睡眠呢？", session_id=SID)

    assert trace["rewrite_applied"] is True
    assert "非勺型高血压" in trace["standalone_question"]
    assert "【对话背景】" in llm.prompts[-1][1]
    assert "非勺型高血压和尿酸有什么关系" in llm.prompts[-1][1]
    assert set(_sources(first)) & set(_sources(second)), "两轮证据来源应有交集"
    names_first = {item.source_name for item in first.evidence.items}
    names_second = {item.source_name for item in second.evidence.items}
    assert names_first & names_second, "两轮证据的具体来源（source_name）应有交集"


def test_sessions_are_isolated(memory) -> None:
    """A8：A 会话的历史绝不能进入 B 会话的改写与 prompt。"""
    llm = FakeLLM()
    svc = _service(memory=memory, llm=llm)
    svc.ask("非勺型高血压和尿酸有什么关系？", session_id="session-aaa-0001")

    svc2, trace = svc.ask_traced("那它和睡眠呢？", session_id="session-bbb-0002")
    assert trace["rewrite_applied"] is False, "B 会话没有历史，不应改写"
    assert "非勺型高血压" not in llm.prompts[-1][1], "B 的 prompt 不得出现 A 的历史"
    assert svc2.status.value != "service_unavailable"


# ---------------- A3：切主体 + 继承固定意图 ----------------


def test_bare_new_entity_inherits_fixed_intent(memory) -> None:
    svc = _service(memory=memory)
    first = svc.ask("高血压不能吃什么？", session_id=SID)
    assert first.query_type is QueryType.DISEASE_AVOID_FOOD

    second, trace = svc.ask_traced("那糖尿病呢？", session_id=SID)
    assert trace["rewrite_applied"] is False, "新主体不能被上一轮主体覆盖"
    assert second.query_type is QueryType.DISEASE_AVOID_FOOD, "应继承上一轮固定意图"
    assert second.status.value != "service_unavailable"


def test_inherit_survives_llm_intent_fallback(memory) -> None:
    """真实 LLM 兜底把 confidence 抬到 0.7 时，裸省略句仍必须继承上一轮固定意图。

    这是真实服务与 e2e 替身的差异点：替身返回 None，confidence 保持 0.6，
    用 confidence 判断也能过；真实 LLM 返回 0.7 就会静默失效。
    """
    svc = _service(memory=memory, intent_fallback=HighConfidenceFallback())
    first = svc.ask("高血压不能吃什么？", session_id=SID)
    assert first.query_type is QueryType.DISEASE_AVOID_FOOD

    second, trace = svc.ask_traced("那糖尿病呢？", session_id=SID)
    assert trace["rewrite_applied"] is False
    assert second.query_type is QueryType.DISEASE_AVOID_FOOD, (
        "LLM 兜底抬高 confidence 后仍应继承上一轮意图"
    )


def test_facet_question_does_not_inherit_intent(memory) -> None:
    svc = _service(memory=memory)
    svc.ask("高血压不能吃什么？", session_id=SID)
    second, trace = svc.ask_traced("那饮食呢？", session_id=SID)
    assert trace["rewrite_applied"] is True
    assert "饮食建议" in trace["standalone_question"]
    assert second.query_type in (QueryType.DISEASE_AVOID_FOOD, QueryType.DISEASE_RECOMMENDED_FOOD)


def test_unknown_new_entity_does_not_inherit(memory) -> None:
    svc = _service(memory=memory)
    svc.ask("高血压不能吃什么？", session_id=SID)
    second, trace = svc.ask_traced("那新冠呢？", session_id=SID)
    assert trace["rewrite_applied"] is False
    assert second.status.value != "service_unavailable"


def test_doc_signal_survives_high_confidence_llm_intent(memory) -> None:
    """v3.2 真机回归：LLM 兜底已给出 open_question 时，文献信号标记仍要打上。

    否则 inherit 看不到 doc_signal，把「那糖尿病的研究进展呢」改回 disease_drugs
    （真机实测：24 条纯图谱证据、文献整轮消失）。
    """

    class _OpenFallback:
        def recognize(self, question):
            from contexts.medical_qa.domain.value_objects import Intent

            return Intent(
                query_type=QueryType.OPEN_QUESTION,
                subject=HealthEntity("糖尿病", DISEASE),
                confidence=0.7,
                raw_question=getattr(question, "text", str(question)),
            )

    svc = _service(memory=memory, intent_fallback=_OpenFallback())
    svc.ask("高血压吃什么药？", session_id=SID)
    second, _ = svc.ask_traced("那糖尿病的研究进展呢？", session_id=SID)
    assert second.query_type is QueryType.OPEN_QUESTION
    assert SourceType.MEDICAL_DOCUMENT.value in _sources(second)


def test_doc_signal_turn_is_not_overridden_by_inherit(memory) -> None:
    """v3.2 真机回归：「那X的研究进展呢」不能被上一轮的固定意图吃掉文献检索。

    反例（重启后真实服务实测）：高血压吃什么药 → 那糖尿病的研究进展呢，
    得到 disease_drugs + 24 条纯图谱证据，文献整轮消失。
    """
    svc = _service(memory=memory)
    svc.ask("高血压吃什么药？", session_id=SID)
    second, _ = svc.ask_traced("那糖尿病的研究进展呢？", session_id=SID)
    assert second.query_type is QueryType.OPEN_QUESTION, "文献信号优先于历史意图"
    assert SourceType.MEDICAL_DOCUMENT.value in _sources(second), "文献检索不能被继承吞掉"


def test_switch_verb_inherits_previous_intent(memory) -> None:
    """v3.2：「换成X」= 主体替换 + 沿用上一轮问法。"""
    svc = _service(memory=memory)
    svc.ask("高血压吃什么药？", session_id=SID)
    second, _ = svc.ask_traced("换成糖尿病", session_id=SID)
    assert second.query_type is QueryType.DISEASE_DRUGS


def test_entity_name_with_predicate_char_inherits(memory) -> None:
    """v3.2：实体名带「会」时继承不能被 clause 判定切断（真实图谱有「会厌炎」）。"""
    svc = _service(memory=memory)
    svc.ask("高血压吃什么药？", session_id=SID)
    second, _ = svc.ask_traced("那会厌炎呢？", session_id=SID)
    assert second.query_type is QueryType.DISEASE_DRUGS


# ---------------- C1：工作记忆主体随原文实体滚动 ----------------


def test_working_subject_rotates_to_new_entity(memory) -> None:
    svc = _service(memory=memory)
    svc.ask("高血压不能吃什么？", session_id=SID)
    svc.ask("那糖尿病呢？", session_id=SID)
    context = memory.load(SID)
    assert context.subject is not None
    assert context.subject.name == "糖尿病", "主体必须滚到本轮原文实体"


# ---------------- A6：超长改写回退，绝不 503 ----------------


def test_overlong_rewrite_falls_back_without_failure(memory) -> None:
    long_name = "长" * 100
    hints = Hints()
    hints.resolve = lambda q: (HealthEntity(long_name, DISEASE),)  # type: ignore[assignment]
    svc = _service(memory=memory)
    svc.dependencies.entity_hints = hints  # type: ignore[assignment]

    svc.ask("那它呢？", session_id=SID)  # 建立 100 字主体
    answer, trace = svc.ask_traced("那它和" + "睡" * 120 + "呢？", session_id=SID)
    assert trace["rewrite_applied"] is False
    assert answer.status.value != "service_unavailable"


# ---------------- A4：记忆库故障不影响问答 ----------------


def test_broken_memory_still_answers() -> None:
    svc = _service(memory=BrokenMemory())
    answer = svc.ask("高血压不能吃什么？", session_id=SID)
    assert isinstance(answer, Answer)
    assert answer.status.value == "ok"
    assert answer.degraded is False
    assert answer.text.strip()


def test_broken_memory_on_second_turn_still_answers() -> None:
    svc = _service(memory=BrokenMemory())
    svc.ask("高血压不能吃什么？", session_id=SID)
    answer = svc.ask("那它呢？", session_id=SID)
    assert answer.status.value != "service_unavailable"

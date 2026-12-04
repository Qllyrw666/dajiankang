"""P3 单测：面向闸门（没有该面就不答）+ 证据守卫（剪越界句）。

三个失败模式的回归防线：
1. 证据里没有科室 → 模型拿常识补一个科室名（「低钙血症 → 内分泌科」）；
2. 证据里没有剂量 → 模型补一个剂量（数值幻觉危害最大）；
3. 引进了**另一个**科室/药名 → 用户无法从依据面板核对。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest

from contexts.medical_qa.application.aspect import aspect_allows_documents
from contexts.medical_qa.application.graph import QAService
from contexts.medical_qa.application.guards import guard_answer
from contexts.medical_qa.application.state import QADependencies
from contexts.medical_qa.domain.enums import EntityType, ReliabilityLevel, SourceType
from contexts.medical_qa.domain.value_objects import Evidence, HealthEntity

pytestmark = pytest.mark.unit

_SUBJECT = "低钙血症"


def _evidence(content: str, *, facet: str, relation: str, value: str = "") -> Evidence:
    return Evidence(
        content,
        SourceType.KNOWLEDGE_GRAPH,
        "知识图谱/子图",
        locator=relation,
        metadata={
            "entity": _SUBJECT,
            "anchor": _SUBJECT,
            "relation": relation,
            "value": value or content.split(" ")[-1],
            "facet": facet,
            "direction": "out",
            "hop": 1,
            "path": [_SUBJECT],
        },
    )


class _Subgraph:
    def __init__(self, items: list[Evidence]) -> None:
        self.items = items
        self.calls: list[dict[str, Any]] = []

    def query_subgraph(self, *, entities, facets, hops=2, limit=40, deadline_at=0.0):
        self.calls.append({"facets": tuple(facets), "hops": hops})
        return list(self.items)


@dataclass
class _Harness:
    subgraph_items: list[Evidence] = field(
        default_factory=lambda: [
            _evidence("低钙血症 建议挂号 内科", facet="department", relation="cure_department"),
            _evidence("低钙血症 就诊科室 血液科", facet="department", relation="belongs_to"),
        ]
    )
    answer: str = "低钙血症建议挂号：内科、血液科。"
    known_names: tuple[str, ...] = ("内科", "血液科", "内分泌科", "心内科")
    kg: Any = field(default_factory=MagicMock)
    docs: Any = field(default_factory=MagicMock)
    llm: Any = field(default_factory=MagicMock)
    cache: Any = field(default_factory=MagicMock)
    reliability: Any = field(default_factory=MagicMock)
    intent_fb: Any = field(default_factory=MagicMock)
    hints: Any = field(default_factory=MagicMock)

    def __post_init__(self) -> None:
        self.kg.query.return_value = []
        self.docs.search.return_value = []
        self.llm.chat.return_value = self.answer
        self.cache.get.return_value = None
        self.reliability.check.return_value = ReliabilityLevel.SUPPORTED
        self.intent_fb.recognize.return_value = None
        self.hints.resolve.side_effect = lambda q: (
            (HealthEntity(_SUBJECT, EntityType.DISEASE),)
            if _SUBJECT in (q.normalized if hasattr(q, "normalized") else str(q))
            else ()
        )
        self.hints.known_names.side_effect = lambda label: (
            self.known_names if label == "Department" else ()
        )
        self.subgraph = _Subgraph(self.subgraph_items)

    def service(self) -> QAService:
        return QAService(
            QADependencies(
                kg=self.kg,
                documents=self.docs,
                llm=self.llm,
                cache=self.cache,
                reliability=self.reliability,
                intent_fallback=self.intent_fb,
                entity_hints=self.hints,
                kb_version_provider=lambda: "kbv1",
                cache_key_prefix="test:",
                kg_subgraph=self.subgraph,
            )
        )


# ---------------- 闸门 ----------------


def test_gate_refuses_without_calling_llm_when_aspect_missing():
    h = _Harness(
        subgraph_items=[
            _evidence("低钙血症 治疗方式 补钙", facet="treatment", relation="cure_way"),
        ]
    )
    answer = h.service().ask("低钙血症看什么科")
    assert h.llm.chat.call_count == 0, "该面没有证据时不得调用 LLM（否则必然用常识补）"
    assert "未收录" in answer.text and _SUBJECT in answer.text
    assert answer.status.value == "insufficient_evidence"
    assert answer.reliability is ReliabilityLevel.UNSUPPORTED
    for banned in ("关系", "facet", "belongs_to", "端口"):
        assert banned not in answer.text


def test_gate_fires_before_empty_result_status():
    """证据整体为空时也要走"未收录该方面"，而不是笼统的空结果。"""
    h = _Harness(subgraph_items=[])
    answer = h.service().ask("低钙血症看什么科")
    assert answer.status.value == "insufficient_evidence"
    assert "就诊科室" in answer.text


def test_aspect_question_does_not_search_documents():
    h = _Harness()
    h.service().ask("低钙血症看什么科")
    assert h.docs.search.call_count == 0, "闭集面向不跑文献"


def test_multi_source_aspects_keep_documents():
    assert aspect_allows_documents("symptoms")
    assert aspect_allows_documents("complications")
    assert not aspect_allows_documents("department")
    assert not aspect_allows_documents("drugs")


# ---------------- 守卫：剪句 ----------------


def test_guard_prunes_sentence_with_unbacked_entity():
    h = _Harness(answer="低钙血症建议挂号：内科、血液科。也可以考虑内分泌科。")
    answer = h.service().ask("低钙血症看什么科")
    assert "血液科" in answer.text
    assert "内分泌科" not in answer.text


def test_guard_prunes_sentence_with_unbacked_dosage():
    h = _Harness(answer="低钙血症建议挂号：内科、血液科。每日补钙 1200 mg 为宜。")
    answer = h.service().ask("低钙血症看什么科")
    assert "血液科" in answer.text
    assert "1200" not in answer.text


def test_guard_falls_back_to_facts_when_everything_pruned():
    h = _Harness(answer="建议去内分泌科。每日补钙 1200 mg 为宜。")
    answer = h.service().ask("低钙血症看什么科")
    assert "内分泌科" not in answer.text
    assert "1200" not in answer.text
    assert "建议挂号" in answer.text and "血液科" in answer.text


def test_guard_keeps_backed_sentences_intact():
    h = _Harness(answer="低钙血症建议挂号：内科、血液科。饮食与复查请遵医嘱。")
    answer = h.service().ask("低钙血症看什么科")
    assert answer.text.startswith("低钙血症建议挂号：内科、血液科。")


# ---------------- 守卫：纯函数边界 ----------------


def test_number_guard_only_flags_numbers_with_units():
    outcome = guard_answer(
        "每天 3 次即可。每次 5 mg。",
        evidence_text="每天 3 次即可",
        check_numbers=True,
    )
    assert outcome.pruned == ("每次 5 mg。",)
    assert outcome.violations == ("5 mg",)


def test_entity_guard_prefers_longest_match():
    """「心内科」命中后，其中的「内科」不再被当成另一个实体。"""
    outcome = guard_answer(
        "可以看心内科。",
        evidence_text="可以看内科",
        target_names=("内科", "心内科"),
        check_numbers=False,
        check_entities=True,
    )
    assert outcome.pruned == ("可以看心内科。",)
    assert outcome.violations == ("心内科",)


def test_entity_guard_is_off_by_default():
    outcome = guard_answer(
        "可以看内分泌科。",
        evidence_text="可以看内科",
        target_names=("内分泌科",),
        check_entities=False,
    )
    assert outcome.pruned == ()

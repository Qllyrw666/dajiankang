"""P2 单测：科室垂直切片（面向识别 → 定向检索 → 双通道 → 分组事实）。

锁定四件事：
1. 面向识别只认「触发词 + 科」，正文里的「内科治疗」不算；
2. 面向命中后**不查 18 类模板**（那条 Cypher 会取回治疗面/描述，把模型带偏）；
3. 科室两条通道都要取到，且 list 属性逐项展开（不是 ``"['内科', '血液科']"``）；
4. prompt 里的【图谱事实】按口径分组，模型只负责组织语言。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest

from contexts.medical_qa.application.aspect import (
    aspect_flag,
    aspect_of_flags,
    grouped_facts,
    missing_aspect_text,
)
from contexts.medical_qa.application.graph import QAService
from contexts.medical_qa.application.state import QADependencies
from contexts.medical_qa.domain.enums import EntityType, QueryType, ReliabilityLevel, SourceType
from contexts.medical_qa.domain.value_objects import Evidence, EvidenceBundle, HealthEntity
from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter

pytestmark = pytest.mark.unit

_SUBJECT = "低钙血症"


def _dept_evidence(value: str, relation: str, direction: str = "out") -> Evidence:
    # 属性通道与关系通道措辞不同（建议挂号 / 就诊科室），否则内容相同的两条
    # 证据会在合并时被去重，分组展示就少一行口径标注。
    predicate = "建议挂号" if relation == "cure_department" else "就诊科室"
    return Evidence(
        content=f"{_SUBJECT} {predicate} {value}",
        source_type=SourceType.KNOWLEDGE_GRAPH,
        source_name="知识图谱/子图",
        locator=relation,
        metadata={
            "entity": _SUBJECT,
            "anchor": _SUBJECT,
            "relation": relation,
            "value": value,
            "facet": "department",
            "direction": direction,
            "hop": 1,
            "path": [_SUBJECT],
        },
    )


class _Subgraph:
    """记录调用参数的子图替身。"""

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
            _dept_evidence("内科", "cure_department", "property"),
            _dept_evidence("血液科", "cure_department", "property"),
            _dept_evidence("血液科", "belongs_to", "out"),
        ]
    )
    kg: Any = field(default_factory=MagicMock)
    docs: Any = field(default_factory=MagicMock)
    llm: Any = field(default_factory=MagicMock)
    cache: Any = field(default_factory=MagicMock)
    reliability: Any = field(default_factory=MagicMock)
    intent_fb: Any = field(default_factory=MagicMock)
    hints: Any = field(default_factory=MagicMock)

    def __post_init__(self) -> None:
        self.kg.query.return_value = [
            Evidence(
                f"{_SUBJECT} 描述 低钙血症是指血清钙低于正常。",
                SourceType.KNOWLEDGE_GRAPH,
                "知识图谱/Disease",
                locator="desc",
                metadata={"entity": _SUBJECT, "query_type": "disease_desc"},
            )
        ]
        self.docs.search.return_value = []
        self.llm.chat.return_value = "低钙血症建议挂号：内科、血液科。"
        self.cache.get.return_value = None
        self.reliability.check.return_value = ReliabilityLevel.SUPPORTED
        self.intent_fb.recognize.return_value = None
        self.hints.resolve.side_effect = lambda q: (
            (HealthEntity(_SUBJECT, EntityType.DISEASE),)
            if _SUBJECT in (q.normalized if hasattr(q, "normalized") else str(q))
            else ()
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


# ---------------- 面向识别 ----------------


@pytest.mark.parametrize(
    "question",
    [
        "低钙血症看什么科",
        "低钙血症挂哪个科",
        "低钙血症属于哪科",
        "低钙血症去哪个科室",
        "低钙血症就诊什么科",
    ],
)
def test_department_aspect_is_detected(question: str):
    from contexts.medical_qa.application.aspect import detect_aspect

    assert detect_aspect(question) == "department"


@pytest.mark.parametrize(
    "question",
    [
        "低钙血症是什么病",
        "低钙血症内科治疗怎么安排",
        "感冒有什么症状",
    ],
)
def test_non_department_questions_are_not_hijacked(question: str):
    from contexts.medical_qa.application.aspect import detect_aspect

    assert detect_aspect(question) != "department"
    assert detect_aspect(question) == ""


def test_aspect_flag_roundtrip():
    assert aspect_flag("department") == "aspect:department"
    assert aspect_of_flags(["rejected", "aspect:department"]) == "department"
    assert aspect_of_flags(["rejected"]) == ""
    assert aspect_of_flags(["aspect:"]) == ""


# ---------------- 定向检索 ----------------


def test_aspect_question_skips_fixed_template_and_queries_single_facet():
    h = _Harness()
    answer = h.service().ask("低钙血症看什么科")
    assert h.kg.query.call_count == 0, "面向问题不得再跑 18 类模板"
    assert len(h.subgraph.calls) == 1
    assert h.subgraph.calls[0]["facets"] == ("department",)
    assert h.subgraph.calls[0]["hops"] == 1, "面向问题只需一跳"
    assert answer.status.value == "ok"


def test_aspect_question_never_calls_llm_intent_fallback():
    h = _Harness()
    h.service().ask("低钙血症看什么科")
    assert h.intent_fb.recognize.call_count == 0, "面向识别是确定性的，不需要 LLM 兜底"


def test_prompt_contains_grouped_facts_and_no_desc_evidence():
    h = _Harness()
    h.service().ask("低钙血症看什么科")
    prompt = h.llm.chat.call_args.args[1]
    assert "建议挂号（分诊口径）：内科、血液科" in prompt
    assert "图谱科室：血液科" in prompt
    assert "低钙血症是指血清钙低于正常" not in prompt, "面向问题不应带 desc 证据"


def test_open_question_without_aspect_still_uses_fixed_template():
    """反向守护：普通问题不得被面向逻辑顺走。"""
    h = _Harness()
    answer = h.service().ask("低钙血症是什么病")
    assert h.kg.query.call_count == 1
    assert answer.query_type is QueryType.DISEASE_DESC


# ---------------- 分组事实与话术 ----------------


def test_grouped_facts_dedupes_within_group_and_keeps_order():
    bundle = EvidenceBundle()
    bundle.extend(
        [
            _dept_evidence("内科", "cure_department", "property"),
            _dept_evidence("血液科", "cure_department", "property"),
            _dept_evidence("血液科", "belongs_to", "out"),
        ]
    )
    facts = grouped_facts(bundle, "department")
    assert facts == ["建议挂号（分诊口径）：内科、血液科", "图谱科室：血液科"]


def test_grouped_facts_ignores_other_facets():
    bundle = EvidenceBundle()
    bundle.add(
        Evidence(
            "低钙血症 描述 概述", SourceType.KNOWLEDGE_GRAPH, "知识图谱/Disease",
            metadata={"entity": _SUBJECT, "facet": "definition"},
        )
    )
    assert grouped_facts(bundle, "department") == []


def test_missing_aspect_text_has_no_internal_terms():
    text = missing_aspect_text(_SUBJECT, "department")
    assert "低钙血症" in text and "就诊科室" in text
    for banned in ("关系", "facet", "端口", "belongs_to"):
        assert banned not in text


# ---------------- 双通道 + list 属性摊平 ----------------


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def query(self, cypher: str, parameters=None, **kwargs):  # noqa: ANN001
        self.calls.append(cypher)
        if "cure_department" in cypher:
            return [{"value": ["内科", "血液科"]}]
        if "belongs_to" in cypher:
            return [{"value": "血液科"}]
        return []


def test_list_property_is_flattened_into_separate_evidence():
    client = _FakeClient()
    adapter = Neo4jKnowledgeGraphAdapter(client=client)
    evidences = adapter.query_subgraph(
        entities=[HealthEntity(_SUBJECT, EntityType.DISEASE)],
        facets=("department",),
        hops=1,
        limit=10,
    )
    contents = [item.content for item in evidences]
    assert "低钙血症 建议挂号 内科" in contents
    assert "低钙血症 建议挂号 血液科" in contents
    assert "低钙血症 就诊科室 血液科" in contents
    assert not any("[" in c for c in contents), "list 属性必须逐项展开，不能塞 Python 字面量"
    assert len(evidences) == 3, "属性两项 + 关系一项（两条通道措辞不同，不做内容合并）"
    assert len(client.calls) == 2, "科室面 = 属性 1 次 + 关系 1 次"

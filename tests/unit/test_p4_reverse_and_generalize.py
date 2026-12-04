"""P4 单测：其余面向泛化 + 反向列表（计数证据）+ 科室作主体。

三个新能力：
1. 「心内科看哪些病」——科室作主体，走一条 Cypher 拿总数与首页；
2. 「感冒药的生产厂商」——数据缺口面向，不查库不调 LLM，直接说未收录；
3. 「阿莫西林颗粒治什么病」——药品作主体的反向问法。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest

from contexts.medical_qa.application.graph import QAService
from contexts.medical_qa.application.state import QADependencies
from contexts.medical_qa.domain.enums import EntityType, QueryType, ReliabilityLevel
from contexts.medical_qa.domain.value_objects import Evidence, HealthEntity
from contexts.medical_qa.infrastructure.entity_resolver import GraphEntityResolver
from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter

pytestmark = pytest.mark.unit


# ---------------- 反向列表：一条 Cypher 返回总数与首页 ----------------


class _CountedClient:
    """入边模板返回 (total, items)；出边/属性模板不应被调用。"""

    def __init__(self, total: int = 328, items: list[str] | None = None) -> None:
        self.total = total
        self.items = items if items is not None else ["感冒", "咳嗽", "发热"]
        self.calls: list[str] = []

    def query(self, cypher: str, parameters=None, **kwargs):  # noqa: ANN001
        self.calls.append(cypher)
        assert "collect(DISTINCT" in cypher, "反向必须用聚合模板一次拿总数"
        return [{"total": self.total, "items": self.items}]


def test_reverse_department_returns_items_and_count_evidence():
    client = _CountedClient()
    adapter = Neo4jKnowledgeGraphAdapter(client=client)
    evidences = adapter.query_subgraph(
        entities=[HealthEntity("心内科", EntityType.DEPARTMENT)],
        facets=("department",),
        hops=1,
        limit=12,
    )
    contents = [item.content for item in evidences]
    assert "感冒 就诊科室 心内科" in contents
    assert any("心内科 关联疾病 共 328 项" == c for c in contents), contents
    count = next(item for item in evidences if item.content.endswith("共 328 项"))
    assert count.metadata["facet"] == "department"
    assert count.metadata["direction"] == "count"
    assert "value" not in count.metadata, "计数证据不能进分组事实"
    assert len(client.calls) == 1, "反向列表只用一条 Cypher"


def test_count_evidence_is_skipped_when_all_items_fit():
    client = _CountedClient(total=2, items=["感冒", "咳嗽"])
    adapter = Neo4jKnowledgeGraphAdapter(client=client)
    evidences = adapter.query_subgraph(
        entities=[HealthEntity("心内科", EntityType.DEPARTMENT)],
        facets=("department",),
        hops=1,
        limit=12,
    )
    assert not any(item.metadata.get("direction") == "count" for item in evidences)


# ---------------- 科室作主体（嵌套抑制） ----------------


def _resolver(names: dict[str, list[str]]) -> GraphEntityResolver:
    client = MagicMock()

    def fake_query(cypher, parameters=None, **kwargs):  # noqa: ANN001
        for label in names:
            if f":{label})" in cypher:
                return [{"name": n} for n in names[label]]
        return []

    client.query.side_effect = fake_query
    return GraphEntityResolver(client=client)


def test_department_subject_resolves_and_suppresses_nested_name():
    resolver = _resolver({"Department": ["心内科", "内科"]})
    hits = resolver.resolve("心内科看哪些病")
    assert [(h.name, h.type) for h in hits] == [("心内科", EntityType.DEPARTMENT)]


def test_department_is_lowest_priority_entity_type():
    resolver = _resolver({"Disease": ["呼吸内科疾病"], "Department": ["呼吸内科"]})
    hits = resolver.resolve("呼吸内科疾病看什么")
    assert hits[0].type is EntityType.DISEASE
    assert hits[0].name == "呼吸内科疾病"


# ---------------- 面向编排 ----------------


@dataclass
class _Harness:
    subject: str = "感冒"
    subject_type: EntityType = EntityType.DISEASE
    answer: str = "感冒常用药包括复方氨酚烷胺片。"
    subgraph_items: list[Evidence] = field(default_factory=list)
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
            (HealthEntity(self.subject, self.subject_type),)
            if self.subject in (q.normalized if hasattr(q, "normalized") else str(q))
            else ()
        )
        self.hints.known_names.return_value = ()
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


class _Subgraph:
    def __init__(self, items: list[Evidence]) -> None:
        self.items = items
        self.calls: list[dict[str, Any]] = []

    def query_subgraph(self, *, entities, facets, hops=2, limit=40, deadline_at=0.0):
        self.calls.append({"facets": tuple(facets), "hops": hops})
        return list(self.items)


def test_existing_fixed_type_is_not_hijacked_by_weak_aspect():
    """「感冒吃什么药」已由 18 类关键词正确分类，面向不得改写类型。"""
    h = _Harness()
    answer = h.service().ask("感冒吃什么药")
    assert answer.query_type is QueryType.DISEASE_DRUGS
    assert h.kg.query.call_count == 1, "固定类型仍走 18 类模板"


def test_drug_reverse_has_templates_but_keeps_fixed_type():
    """药品反查（阿莫西林颗粒治什么病）已由 18 类 DRUG_DISEASES 覆盖：

    面向层**不夺权**（它的规则更准），但子图侧的双向模板仍然可用——
    这是"复用同一管线"而不是"改写所有问题类型"。
    """
    h = _Harness(subject="阿莫西林颗粒", subject_type=EntityType.DRUG)
    answer = h.service().ask("阿莫西林颗粒治什么病")
    assert answer.query_type is QueryType.DRUG_DISEASES

    # 反向模板本身可用：Drug 主体在 drugs 面上走入边（计数模板）
    client = _CountedClient(total=5, items=["感冒", "咽炎"])
    adapter = Neo4jKnowledgeGraphAdapter(client=client)
    evidences = adapter.query_subgraph(
        entities=[HealthEntity("阿莫西林颗粒", EntityType.DRUG)],
        facets=("drugs",),
        hops=1,
        limit=6,
    )
    assert "感冒 常用药物 阿莫西林颗粒" in [item.content for item in evidences]


def test_department_subject_implies_department_aspect():
    """「心内科看哪些病」里"科"在实体名内部，靠文本触发词匹配不到，必须用主语类型。"""
    from contexts.medical_qa.application.aspect import detect_aspect

    assert detect_aspect("心内科看哪些病") == ""
    assert detect_aspect("心内科看哪些病", subject_type=EntityType.DEPARTMENT) == "department"


def test_department_subject_question_uses_single_facet():
    h = _Harness(
        subject="心内科",
        subject_type=EntityType.DEPARTMENT,
        answer="心内科关联 328 种疾病。",
        subgraph_items=[
            Evidence(
                "感冒 就诊科室 心内科",
                source_type=__import__(
                    "contexts.medical_qa.domain.enums", fromlist=["SourceType"]
                ).SourceType.KNOWLEDGE_GRAPH,
                source_name="知识图谱/子图",
                locator="belongs_to",
                metadata={
                    "entity": "心内科", "anchor": "心内科", "relation": "belongs_to",
                    "value": "感冒", "facet": "department", "direction": "in", "hop": 1,
                    "path": ["心内科"],
                },
            )
        ],
    )
    h.service().ask("心内科看哪些病")
    assert h.kg.query.call_count == 0, "科室主体不得再跑 18 类模板"
    assert h.subgraph.calls[0]["facets"] == ("department",)
    assert h.subgraph.calls[0]["hops"] == 1


def test_manufacturer_answers_honestly_without_calling_llm():
    """厂商是已知数据缺口：不调 LLM，直接说未收录并说明是数据缺口。"""
    h = _Harness()
    answer = h.service().ask("感冒药的生产厂商是谁")
    assert h.llm.chat.call_count == 0
    assert answer.status.value == "insufficient_evidence"
    assert "未收录" in answer.text and "厂商" in answer.text
    assert "已知数据缺口" in answer.text
    for banned in ("关系", "facet", "drugs_of"):
        assert banned not in answer.text


class _NoopClient:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def query(self, cypher: str, parameters=None, **kwargs):  # noqa: ANN001
        self.calls.append(cypher)
        return []


def test_manufacturer_facet_issues_no_cypher():
    """数据缺口关系不产模板：厂商面一次 Cypher 都不该发。"""
    client = _NoopClient()
    adapter = Neo4jKnowledgeGraphAdapter(client=client)
    assert adapter.query_subgraph(
        entities=[HealthEntity("感冒", EntityType.DISEASE)],
        facets=("manufacturer",),
        hops=1,
        limit=10,
    ) == []
    assert client.calls == []

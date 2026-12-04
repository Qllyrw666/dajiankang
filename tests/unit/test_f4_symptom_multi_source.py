"""F4：症状类问题的多路召回回归（用户裁决：症状→疾病必须每路同查）。

覆盖三条互相独立的缺陷：
1. 意图：主体是症状却被「是什么」判成疾病—描述（disease_desc），图谱必然查空；
2. 实体：口语说法「嗓子疼」不在图谱名称表里，实体提示为空；
3. 路由：固定类只查图谱，KG 有结果时不查文献，sources 无法同时覆盖两类来源。

反向守护：疾病名问题（「高血压是什么情况」）仍走疾病—描述；同义词不得凭空虚造图谱
不存在的名称；扩展只作用于查询侧，不改 ``Question.text``。
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from contexts.medical_qa.composition import build_service
from contexts.medical_qa.domain.enums import (
    EntityType,
    QueryType,
    ReliabilityLevel,
    SourceType,
)
from contexts.medical_qa.domain.evidence_rules import evidence_targets_subject
from contexts.medical_qa.domain.services import RuleBasedIntentRecognizer
from contexts.medical_qa.domain.value_objects import (
    Evidence,
    EvidenceBundle,
    HealthEntity,
    Question,
)
from contexts.medical_qa.infrastructure.entity_resolver import (
    ALL_NAMES_CYPHERS,
    GraphEntityResolver,
)

pytestmark = pytest.mark.unit

SYMPTOM = EntityType.SYMPTOM
DISEASE = EntityType.DISEASE

GRAPH_NAMES: dict[str, list[str]] = {
    "Disease": ["高血压", "感冒", "流行性感冒"],
    "Symptom": ["咽痛", "喉咙痛"],
    "Drug": [],
    "Food": [],
    "Check": [],
}


def _resolver(names: dict[str, list[str]] = GRAPH_NAMES) -> GraphEntityResolver:
    client = MagicMock()

    def fake_query(cypher, parameters=None, **kwargs):
        for label, expected in ALL_NAMES_CYPHERS.items():
            if cypher == expected:
                return [{"name": n} for n in names.get(label, [])]
        return []

    client.query.side_effect = fake_query
    return GraphEntityResolver(client=client)


# ---------------- 实体：同义词 → 库内名称 ----------------


def test_synonym_maps_sore_throat_to_library_symptom() -> None:
    """「嗓子疼」应映射到图谱真实症状名，并把用户说法保留为别名。"""
    question = Question.of("嗓子疼是什么情况？")
    before = question.text
    hits = _resolver().resolve(question)
    assert hits, "口语症状说法应产出实体提示"
    assert hits[0].name == "咽痛"
    assert hits[0].type is SYMPTOM
    assert "嗓子疼" in hits[0].aliases, "用户说法必须保留为别名，供证据指向性判定使用"
    assert question.text == before, "查询扩展不得改写原问题"


def test_synonym_ignores_name_absent_from_graph() -> None:
    """同义词目标在库内不存在时不得凭空造实体（避免伪造图谱名）。"""
    names = {**GRAPH_NAMES, "Symptom": ["呼吸困难"]}
    assert _resolver(names).resolve("嗓子疼是什么情况？") == ()


# ---------------- 意图：症状主体覆盖疾病—描述 ----------------


def test_symptom_hint_overrides_disease_desc() -> None:
    """「是什么情况」命中「是什么」时，症状主体应修正为症状—疾病。"""
    hints = (HealthEntity("咽痛", SYMPTOM, aliases=("嗓子疼",)),)
    intent = RuleBasedIntentRecognizer().recognize(Question.of("嗓子疼是什么情况？"), hints)
    assert intent.query_type is QueryType.SYMPTOM_DISEASES
    assert intent.subject.name == "咽痛"
    assert intent.subject.type is SYMPTOM


def test_disease_hint_keeps_disease_desc() -> None:
    """反向守护：疾病名 + 「是什么情况」仍是疾病—描述。"""
    hints = (HealthEntity("高血压", DISEASE),)
    intent = RuleBasedIntentRecognizer().recognize(Question.of("高血压是什么情况？"), hints)
    assert intent.query_type is QueryType.DISEASE_DESC
    assert intent.subject.name == "高血压"


# ---------------- 路由 + 检索：KG 有结果也要查文献 ----------------


def _kg_evidence(diseases: list[str], entity: str) -> list[Evidence]:
    return [
        Evidence(
            content=name,
            source_type=SourceType.KNOWLEDGE_GRAPH,
            source_name="知识图谱/Symptom",
            locator="has_symptom",
            score=1.0,
            metadata={"entity": entity, "entity_type": "symptom"},
        )
        for name in diseases
    ]


def _doc_evidence(content: str) -> Evidence:
    return Evidence(
        content=content,
        source_type=SourceType.MEDICAL_DOCUMENT,
        source_name="文献A",
        locator="第1页/块1",
    )


def _service(*, hints, kg_items, doc_items):
    kg = MagicMock()
    kg.query.return_value = list(kg_items)
    kg.ping.return_value = True
    docs = MagicMock()
    docs.search.return_value = list(doc_items)
    docs.ping.return_value = True
    llm = MagicMock()
    llm.chat.return_value = "资料显示可能与感冒、流行性感冒等疾病有关。"
    llm.ping.return_value = True
    cache = MagicMock()
    cache.get.return_value = None
    rel = MagicMock()
    rel.check.return_value = ReliabilityLevel.PARTIALLY_SUPPORTED
    fb = MagicMock()
    fb.recognize.return_value = None
    entity_hints = MagicMock()
    entity_hints.resolve.return_value = hints
    return build_service(
        overrides={
            "kg": kg,
            "documents": docs,
            "llm": llm,
            "cache": cache,
            "reliability": rel,
            "intent_fallback": fb,
            "entity_hints": entity_hints,
            "kb_version_provider": lambda: "testkb",
        }
    ), kg, docs


def test_symptom_diseases_queries_documents_even_when_kg_has_evidence() -> None:
    """症状→疾病：图谱已有结果时仍必须查文献，合并后 sources 同时覆盖两类来源。"""
    hints = (HealthEntity("咽痛", SYMPTOM, aliases=("嗓子疼",)),)
    svc, kg, docs = _service(
        hints=hints,
        kg_items=_kg_evidence(["感冒", "流行性感冒"], "咽痛"),
        doc_items=[_doc_evidence("上呼吸道感染常伴咽部不适。")],
    )
    answer = svc.ask("嗓子疼是什么情况？")
    assert kg.query.call_count == 1
    assert docs.search.call_count == 1, "图谱命中不应跳过文献召回"
    assert answer.query_type is QueryType.SYMPTOM_DISEASES
    assert answer.evidence.distinct_source_count == 2
    assert answer.status.value not in ("no_result", "rejected")
    assert answer.text.strip()
    assert answer.disclaimer, "必须带免责声明"


def test_disease_fixed_type_keeps_single_source() -> None:
    """反向守护：其余固定类不因本次改动多查文献（零性能回退）。"""
    hints = (HealthEntity("高血压", DISEASE),)
    svc, _, docs = _service(
        hints=hints,
        kg_items=[_kg_evidence(["杏仁"], "高血压")],
        doc_items=[_doc_evidence("高血压患者应限制钠盐。")],
    )
    svc.ask("高血压不能吃什么？")
    assert docs.search.call_count == 0


# ---------------- 证据指向性：同义词不算「不指向主体」 ----------------


def test_synonym_alias_makes_document_evidence_target_subject() -> None:
    """文献用「嗓子疼」表述、问题主体是「咽痛」时，仍应判定指向同一主体。"""
    bundle = EvidenceBundle()
    bundle.add(_doc_evidence("嗓子疼多由病毒性上呼吸道感染引起。"))
    subject = HealthEntity("咽痛", SYMPTOM, aliases=("嗓子疼",))
    assert evidence_targets_subject(bundle, subject) is True


def test_without_alias_same_document_does_not_target_subject() -> None:
    """无别名通道时保持原有保守判定（不放大命中面）。"""
    bundle = EvidenceBundle()
    bundle.add(_doc_evidence("嗓子疼多由病毒性上呼吸道感染引起。"))
    assert evidence_targets_subject(bundle, HealthEntity("咽痛", SYMPTOM)) is False

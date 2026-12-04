"""v5 单测：口语别名与跨类型主体（用户抱怨的两条路径）。

覆盖：
- "发烧" → 图谱真实症状 "发热"（旧实现只收录嗓子类 8 条同义词）；
- 别名只追加在既有候选之后，**不改变前几个的顺序**；
- 别名目标不在图谱名称表时不得凭空造实体；
- "发烧吃什么药" 的主体必须保留为 发热(Symptom)，而不是被造成 Disease；
- 疾病主体不受影响（反向守护）。
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from contexts.medical_qa.domain.enums import EntityType, QueryType
from contexts.medical_qa.domain.services import RuleBasedIntentRecognizer
from contexts.medical_qa.domain.value_objects import HealthEntity, Question
from contexts.medical_qa.infrastructure.entity_resolver import (
    ALL_NAMES_CYPHERS,
    GraphEntityResolver,
)

pytestmark = pytest.mark.unit

NAMES: dict[str, list[str]] = {
    "Disease": ["难产", "上消化道出血", "感冒", "高血压"],
    "Symptom": ["发热", "咽痛", "呼吸困难"],
    "Drug": [],
    "Food": [],
    "Check": [],
}


def _resolver(names: dict[str, list[str]] = NAMES) -> GraphEntityResolver:
    client = MagicMock()

    def fake_query(cypher, parameters=None, **kwargs):
        for label, expected in ALL_NAMES_CYPHERS.items():
            if cypher == expected:
                return [{"name": n} for n in names.get(label, [])]
        return []

    client.query.side_effect = fake_query
    return GraphEntityResolver(client=client)


def test_colloquial_fever_maps_to_graph_symptom() -> None:
    hits = _resolver().resolve("发烧怎么办")
    assert hits, "口语症状应产出实体"
    assert hits[0].name == "发热"
    assert hits[0].type is EntityType.SYMPTOM
    assert "发烧" in hits[0].aliases


def test_alias_does_not_reorder_existing_hits() -> None:
    """别名追加在尾部：前两个长名疾病的顺序必须与旧行为一致。"""
    resolver = GraphEntityResolver(client=_resolver().client, max_hits=10)
    hits = resolver.resolve("上消化道出血和难产有哪些症状，有点发烧")
    names = [h.name for h in hits]
    assert names[:2] == ["上消化道出血", "难产"]
    assert names.index("发热") > names.index("难产")


def test_alias_target_absent_produces_no_entity() -> None:
    names = {**NAMES, "Symptom": ["呼吸困难"]}
    assert _resolver(names).resolve("发烧怎么办") == ()


def test_cross_type_subject_keeps_symptom_type() -> None:
    hits = (HealthEntity("发热", EntityType.SYMPTOM, aliases=("发烧",)),)
    intent = RuleBasedIntentRecognizer().recognize(Question.of("发烧吃什么药"), hits)
    assert intent.query_type is QueryType.DISEASE_DRUGS
    assert intent.subject.name == "发热"
    assert intent.subject.type is EntityType.SYMPTOM


def test_disease_subject_is_not_downgraded() -> None:
    hits = (HealthEntity("高血压", EntityType.DISEASE),)
    intent = RuleBasedIntentRecognizer().recognize(Question.of("高血压吃什么药"), hits)
    assert intent.subject.name == "高血压"
    assert intent.subject.type is EntityType.DISEASE


def test_cross_type_helper_distinguishes() -> None:
    from contexts.medical_qa.domain.facets import is_cross_type

    symptom_intent = RuleBasedIntentRecognizer().recognize(
        Question.of("发烧吃什么药"), (HealthEntity("发热", EntityType.SYMPTOM),)
    )
    disease_intent = RuleBasedIntentRecognizer().recognize(
        Question.of("高血压吃什么药"), (HealthEntity("高血压", EntityType.DISEASE),)
    )
    assert is_cross_type(symptom_intent) is True
    assert is_cross_type(disease_intent) is False

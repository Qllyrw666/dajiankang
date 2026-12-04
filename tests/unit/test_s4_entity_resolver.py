"""S4-3 单元测试：运行时图谱实体解析器（mock 客户端，不连 Neo4j）。"""

from __future__ import annotations

import unicodedata
from unittest.mock import MagicMock

import pytest

from contexts.medical_qa.domain.enums import EntityType
from contexts.medical_qa.domain.value_objects import Question
from contexts.medical_qa.infrastructure.entity_resolver import (
    ALL_NAMES_CYPHERS,
    LABEL_ENTITY_TYPES,
    GraphEntityResolver,
)
from contexts.medical_qa.infrastructure.errors import ServiceUnavailableError
from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient

pytestmark = pytest.mark.unit

NAMES: dict[str, list[str]] = {
    "Disease": ["难产", "上消化道出血", "感冒"],
    "Symptom": ["骨软化症骨盆", "呼吸困难"],
    "Drug": ["甘油氯化钠注射液", "甲钴胺注射液"],
    "Food": ["豆腐", "冻豆腐", "海参（水浸）"],
    "Check": ["泪液电解质", "血管性血友病因子抗原（vWF:,Ag）"],
    # v6：科室可作主体（反向问法「心内科看哪些病」）
    "Department": ["心内科", "内科", "呼吸内科"],
}


@pytest.fixture
def client() -> MagicMock:
    c = MagicMock()

    def fake_query(cypher, parameters=None, **kwargs):
        for label, expected in ALL_NAMES_CYPHERS.items():
            if cypher == expected:
                return [{"name": n} for n in NAMES[label]]
        return []

    c.query.side_effect = fake_query
    return c


def test_name_lookup_cyphers_are_readonly_constants():
    assert set(ALL_NAMES_CYPHERS) == set(LABEL_ENTITY_TYPES)
    assert set(LABEL_ENTITY_TYPES) == {
        "Disease", "Symptom", "Drug", "Food", "Check", "Department",
    }
    for label, cypher in ALL_NAMES_CYPHERS.items():
        Neo4jReadOnlyClient.assert_read_only(cypher)
        assert cypher.startswith(f"MATCH (n:{label})")
        assert "$" not in cypher, "名称表查询不携带任何参数"
        assert "RETURN DISTINCT" in cypher


def test_label_mapping_covers_six_subject_types():
    types = {t for t, _ in LABEL_ENTITY_TYPES.values()}
    assert types == {
        EntityType.DISEASE, EntityType.SYMPTOM, EntityType.DRUG,
        EntityType.FOOD, EntityType.EXAM, EntityType.DEPARTMENT,
    }
    # 厂商数据不可用（251 条两端同名），永不作主体
    assert "Producer" not in ALL_NAMES_CYPHERS
    assert LABEL_ENTITY_TYPES["Department"][1] == max(
        priority for _, priority in LABEL_ENTITY_TYPES.values()
    ), "科室优先级最低，避免抢走同名疾病/症状"


def test_resolve_orders_by_longest_matched_name(client):
    resolver = GraphEntityResolver(client=client, max_hits=10)
    hits = resolver.resolve("上消化道出血和难产有哪些症状")
    assert [h.name for h in hits][:2] == ["上消化道出血", "难产"]
    assert all(h.type is EntityType.DISEASE for h in hits[:2])


@pytest.mark.parametrize(
    "text,label,entity_type",
    [
        ("难产有哪些症状", "Disease", EntityType.DISEASE),
        ("骨软化症骨盆可能是什么疾病", "Symptom", EntityType.SYMPTOM),
        ("甘油氯化钠注射液主要治疗什么疾病", "Drug", EntityType.DRUG),
        ("豆腐与哪些疾病存在限制关系", "Food", EntityType.FOOD),
        ("泪液电解质这项检查对应哪些疾病", "Check", EntityType.EXAM),
    ],
)
def test_each_label_maps_to_its_entity_type(client, text, label, entity_type):
    resolver = GraphEntityResolver(client=client)
    hits = resolver.resolve(Question.of(text))
    assert hits, f"{label} 应命中实体"
    assert hits[0].type is entity_type
    assert hits[0].is_identified
    assert hits[0].name in [unicodedata.normalize("NFKC", n) for n in NAMES[label]]


def test_empty_or_unmatched_text_returns_no_hints(client):
    resolver = GraphEntityResolver(client=client)
    assert resolver.resolve("") == ()
    assert resolver.resolve("   ") == ()
    assert resolver.resolve("今天天气怎么样") == ()


def test_max_hits_limits_candidates(client):
    resolver = GraphEntityResolver(client=client, max_hits=2)
    hits = resolver.resolve("难产上消化道出血感冒有哪些症状")
    assert len(hits) == 2


def test_names_are_fetched_once_then_cached(client):
    resolver = GraphEntityResolver(client=client)
    resolver.resolve("难产有哪些症状")
    resolver.resolve("豆腐与哪些疾病有关")
    assert client.query.call_count == len(ALL_NAMES_CYPHERS)
    resolver.clear_cache()
    resolver.resolve("感冒怎么预防")
    assert client.query.call_count == 2 * len(ALL_NAMES_CYPHERS)


def test_fullwidth_graph_name_matches_halfwidth_user_text(client):
    """用户写半角括号、图谱存全角：NFKC 归一化后仍能识别。"""
    resolver = GraphEntityResolver(client=client)
    hits = resolver.resolve("海参(水浸)适合吃吗")
    assert any(h.name == "海参(水浸)" and h.type is EntityType.FOOD for h in hits)
    hits2 = resolver.resolve("血管性血友病因子抗原(vWF:,Ag)对应哪些疾病")
    assert any(
        h.name == "血管性血友病因子抗原(vWF:,Ag)" and h.type is EntityType.EXAM
        for h in hits2
    )


def test_lookup_failure_degrades_to_empty_hints_without_raising():
    c = MagicMock()
    c.query.side_effect = ServiceUnavailableError()
    resolver = GraphEntityResolver(client=c)
    assert resolver.resolve("难产有哪些症状") == ()


def test_short_names_are_ignored():
    c = MagicMock()

    def fake_query(cypher, parameters=None, **kwargs):
        for label, expected in ALL_NAMES_CYPHERS.items():
            if cypher == expected:
                names = ["米"] if label == "Food" else []
                return [{"name": n} for n in names]
        return []

    c.query.side_effect = fake_query
    resolver = GraphEntityResolver(client=c)
    assert resolver.resolve("小米粥怎么吃") == ()

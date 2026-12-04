"""v5 单测：子图召回（症状→疾病排序、二跳画像、元数据契约、预算）。

重点：
- ``metadata["entity"]`` 必须是**根实体**（指向性判定依赖它），``anchor`` 才是事实归属；
- 单症状场景下，"感冒"必须靠先验 + 排序进 Top3（不依赖字典序巧合）；
- 证据内容是可成句的三元组，不再是裸词条；
- 截止时间到点返回空/已得证据，不抛异常。
"""

from __future__ import annotations

import time
from unittest.mock import MagicMock

import pytest

from contexts.medical_qa.domain.enums import EntityType, SourceType
from contexts.medical_qa.domain.value_objects import HealthEntity
from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter
from contexts.medical_qa.infrastructure.subgraph_queries import (
    CANDIDATE_CYPHER,
    COVERAGE_CYPHER,
    PROFILE_CYPHER,
    RELATION_LIST_CYPHER,
)

pytestmark = pytest.mark.unit


def _client() -> MagicMock:
    client = MagicMock()

    def fake_query(cypher, parameters=None, **kwargs):
        parameters = parameters or {}
        if cypher == CANDIDATE_CYPHER:
            return [
                {"disease": "感冒", "hit": 1},
                {"disease": "肺炎", "hit": 1},
                {"disease": "阿米巴病", "hit": 1},
            ]
        if cypher == COVERAGE_CYPHER:
            return [{"disease": n, "coverage": 20} for n in parameters.get("names", [])]
        if cypher == PROFILE_CYPHER:
            return [
                {"disease": n, "desc": "上呼吸道感染", "cause": "病毒感染"}
                for n in parameters.get("names", [])
            ]
        if cypher == RELATION_LIST_CYPHER["command_drug"]:
            return [{"disease": "感冒", "items": ["复方氨酚烷胺片", "对乙酰氨基酚片"]}]
        if cypher == RELATION_LIST_CYPHER["recommand_drug"]:
            return []
        if cypher == RELATION_LIST_CYPHER["has_symptom"]:
            return [{"disease": "感冒", "items": ["发热", "咳嗽"]}]
        return []

    client.query.side_effect = fake_query
    return client


def _adapter() -> Neo4jKnowledgeGraphAdapter:
    return Neo4jKnowledgeGraphAdapter(client=_client())


def test_symptom_subgraph_ranks_common_cold_and_builds_triples() -> None:
    evidences = _adapter().query_subgraph(
        entities=[HealthEntity("发热", EntityType.SYMPTOM)],
        facets=("symptoms", "drugs", "definition"),
        hops=2,
        limit=40,
    )
    assert evidences
    contents = [e.content for e in evidences]
    # v6：入边证据改用「宾语 正向谓词 主体」的语序（旧断言锁的是手写入边谓词
    # 「可能相关疾病」，读起来主语错位）。语义不变，只是主语换成真实疾病。
    assert any("感冒 常见症状 发热" == c for c in contents)
    assert any("复方氨酚烷胺片" in c for c in contents)
    assert all(e.source_type is SourceType.KNOWLEDGE_GRAPH for e in evidences)


def test_metadata_contract_root_entity_and_path() -> None:
    evidences = _adapter().query_subgraph(
        entities=[HealthEntity("发热", EntityType.SYMPTOM)],
        facets=("symptoms", "drugs", "definition"),
        hops=2,
        limit=40,
    )
    for item in evidences:
        assert item.metadata["entity"] == "发热", "指向性判定依赖根实体"
        assert item.metadata["path"][0] == "发热"
        assert item.metadata["hop"] in (1, 2)
        assert item.metadata["anchor"]


def test_deadline_expired_returns_empty_without_raising() -> None:
    evidences = _adapter().query_subgraph(
        entities=[HealthEntity("发热", EntityType.SYMPTOM)],
        facets=("symptoms",),
        hops=2,
        limit=40,
        deadline_at=time.monotonic() - 1.0,
    )
    assert evidences == []


def test_limit_caps_total_evidence() -> None:
    evidences = _adapter().query_subgraph(
        entities=[HealthEntity("发热", EntityType.SYMPTOM)],
        facets=("symptoms", "drugs", "definition"),
        hops=2,
        limit=2,
    )
    assert len(evidences) <= 2


def test_unknown_facet_is_ignored() -> None:
    assert (
        _adapter().query_subgraph(
            entities=[HealthEntity("发热", EntityType.SYMPTOM)],
            facets=("not_a_facet",),
            hops=1,
        )
        == []
    )


def test_empty_entities_returns_empty() -> None:
    assert _adapter().query_subgraph(entities=[], facets=("symptoms",)) == []


def test_disease_entity_reads_properties_and_relations() -> None:
    client = MagicMock()
    client.query.side_effect = lambda cypher, parameters=None, **kw: (
        [{"value": "常见于呼吸道感染"}] if "d.desc" in cypher else []
    )
    evidences = Neo4jKnowledgeGraphAdapter(client=client).query_subgraph(
        entities=[HealthEntity("感冒", EntityType.DISEASE)],
        facets=("definition",),
        hops=1,
    )
    assert evidences
    assert "感冒 简介 常见于呼吸道感染" == evidences[0].content

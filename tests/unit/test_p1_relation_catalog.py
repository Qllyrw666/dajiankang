"""P1 单测：关系目录单一真源、数据缺口关系不产模板、方向感知的证据语序。

锁定三件事：
1. ``domain.relations`` 是唯一真源——facets / 子图模板 / 依据标签都从它派生，
   任一模块私自加一条关系就会红；
2. ``drugs_of`` 是数据缺口：**不得生成任何查询模板**，否则邻域兜底会把
   「X 的生产厂商是 X」这类自指事实抖出来；
3. 入边证据用「宾语 正向谓词 主体」的语序（``感冒 就诊科室 心内科``），
   不再手写「心内科 相关科室 感冒」这种主语错位的句子。
"""

from __future__ import annotations

import pytest

from contexts.medical_qa.domain import facets
from contexts.medical_qa.domain.evidence_labels import locator_label
from contexts.medical_qa.domain.relations import (
    FACET_OF_RELATION,
    FACET_RELATIONS as CATALOG_FACET_RELATIONS,
    IN_EDGES,
    OUT_EDGES,
    RELATION_CATALOG,
    RELATIONS,
    SUBJECT_LABELS,
)
from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter
from contexts.medical_qa.infrastructure.subgraph_queries import (
    HOP_IN,
    HOP_OUT,
    RELATION_LIST_CYPHER,
    RELATION_PREDICATES,
)

pytestmark = pytest.mark.unit


# ---------------- 目录即真源 ----------------


def test_catalog_covers_ten_relations():
    assert len(RELATION_CATALOG) == 10
    assert RELATIONS == frozenset(RELATION_CATALOG)
    assert facets.RELATIONS == RELATIONS, "facets 必须从目录派生"


def test_facet_relations_match_catalog():
    for facet, relations in CATALOG_FACET_RELATIONS.items():
        assert facets.FACET_RELATIONS[facet] == relations, facet
    # facet 键集合与 FACET_PROPERTIES 一致（不会有面没有关系表、也不会有孤儿面）
    assert set(facets.FACET_RELATIONS) == set(facets.FACET_PROPERTIES)


def test_relation_facets_is_derived_from_catalog():
    for rel, facet in FACET_OF_RELATION.items():
        assert rel in facets.FACET_RELATIONS[facet]


def test_every_relation_has_evidence_label():
    for rel in RELATION_CATALOG:
        assert locator_label(rel), rel
    # F3 既有契约：复合 locator 与短标签不能退化
    assert locator_label("no_eat") == "忌吃"
    assert locator_label("has_symptom") == "症状"
    assert locator_label("command_drug|recommand_drug") == "药品"
    assert locator_label("do_eat|recommand_eat") == "宜吃"


def test_subject_labels_exclude_producer_but_include_department():
    assert SUBJECT_LABELS["disease"] == "Disease"
    assert SUBJECT_LABELS["department"] == "Department"
    assert "manufacturer" not in SUBJECT_LABELS
    assert set(SUBJECT_LABELS.values()) == {
        "Disease", "Symptom", "Drug", "Food", "Check", "Department",
    }


# ---------------- 数据缺口关系不产模板 ----------------


def test_data_gap_relation_has_no_query_template():
    assert ("Drug", "drugs_of") not in HOP_OUT
    assert not any(rel == "drugs_of" for _, rel in (*HOP_OUT, *HOP_IN))
    assert "drugs_of" not in RELATION_LIST_CYPHER
    assert OUT_EDGES.get("Drug", ()) == (), "Drug 的出边只剩数据缺口关系，必须为空"


def test_usable_relations_have_both_direction_capability():
    for rel, spec in RELATION_CATALOG.items():
        if not spec.is_usable:
            continue
        assert any(r == rel for _, r in HOP_OUT), rel
        assert (spec.from_label, rel) in HOP_OUT, rel
        assert rel in IN_EDGES.get(spec.to_label, ()), rel
        assert (spec.to_label, rel) in HOP_IN, rel


def test_predicates_are_forward_only():
    """入边不再有独立谓词：三元组只剩 (目标标签, 正向谓词)。"""
    for rel, value in RELATION_PREDICATES.items():
        assert len(value) == 2, rel
        assert value[1] == RELATION_CATALOG[rel].label


# ---------------- 方向感知的证据语序 ----------------


def _evidence(**kwargs):
    params = dict(
        root="感冒", anchor="感冒", relation="belongs_to", value="心内科",
        hop=1, facet="department", direction="out", predicate="就诊科室",
        path=("感冒",), seen=set(), score=1.0,
    )
    params.update(kwargs)
    return Neo4jKnowledgeGraphAdapter._subgraph_evidence(**params)


def test_out_edge_reads_subject_predicate_object():
    item = _evidence(direction="out")
    assert item is not None
    assert item.content == "感冒 就诊科室 心内科"


def test_in_edge_swaps_to_real_subject():
    """反向（科室→疾病）时主语必须是真实疾病，而不是把科室当主语。"""
    item = _evidence(root="心内科", value="感冒", direction="in", anchor="心内科")
    assert item is not None
    assert item.content == "感冒 就诊科室 心内科"


def test_two_hop_keeps_profile_subject():
    item = _evidence(
        root="发热", anchor="感冒", relation="command_drug", value="复方氨酚烷胺片",
        hop=2, facet="drugs", direction="out", predicate="常用药物",
        path=("发热", "感冒"),
    )
    assert item is not None
    assert item.content == "感冒 常用药物 复方氨酚烷胺片"


def test_metadata_contract_survives_swap():
    item = _evidence(root="心内科", value="感冒", direction="in", anchor="心内科")
    assert item is not None
    assert item.metadata["entity"] == "心内科", "指向性判定依赖根实体"
    assert item.metadata["direction"] == "in"

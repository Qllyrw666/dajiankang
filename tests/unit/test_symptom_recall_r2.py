"""口语症状召回与多症状严格交集（2026-12-05 评审后的 r2 批次）。

覆盖三件事（对应评审 P0-1 / P0-2 / P0-3）：
1. 多症状只认 ``hit == 症状数`` 的共同疾病——并集 top3（实测是「脑出血」）不得当结论；
2. 口语同义词：填充词归一（「鼻子还会流血」）、surface 已是图谱名不重复映射、alias 合并；
3. 闸门改按"证据是否指向主体"，且降级场景保持 F1 的 insufficient 语义。
"""

from __future__ import annotations

import time
from unittest.mock import MagicMock

import pytest

from config.settings import Settings
from contexts.medical_qa.composition import build_service
from contexts.medical_qa.domain.enums import AnswerStatus, EntityType, SourceType
from contexts.medical_qa.domain.value_objects import Evidence, HealthEntity, Intent, Question
from contexts.medical_qa.infrastructure.entity_resolver import (
    SYMPTOM_SYNONYMS,
    GraphEntityResolver,
)
from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter
from contexts.medical_qa.infrastructure.subgraph_queries import CANDIDATE_CYPHER

pytestmark = pytest.mark.unit

QUESTION = "鼻子还会流血眼睛发涩怎么回事？应该吃什么药"


# ---------------- 1. 多症状严格交集 ----------------


class _CypherClient:
    """按 Cypher 特征返回固定行的只读替身。"""

    def __init__(self, candidate_rows: list[dict] | None = None) -> None:
        self.candidate_rows = candidate_rows or []
        self.calls: list[str] = []

    def query(self, cypher: str, parameters=None):  # noqa: ANN001
        self.calls.append(cypher)
        if cypher == CANDIDATE_CYPHER:
            return list(self.candidate_rows)
        return []


def _adapter(candidate_rows: list[dict]) -> tuple[Neo4jKnowledgeGraphAdapter, _CypherClient]:
    client = _CypherClient(candidate_rows)
    adapter = Neo4jKnowledgeGraphAdapter(client=client, settings=Settings(_env_file=None))
    return adapter, client


def _ranked(adapter: Neo4jKnowledgeGraphAdapter, symptoms: list[str]):
    # deadline 是绝对时间（与 time.monotonic() 比较），必须给未来值
    return adapter._ranked_disease_evidence(
        symptoms, ("symptoms",), 1, time.monotonic() + 60, budget=40, seen=set()
    )


def test_multi_symptom_requires_strict_intersection():
    """两个症状没有共同疾病时：并集候选（hit=1）必须被全部丢弃，返回空。"""
    adapter, client = _adapter(
        [
            {"disease": "脑出血", "hit": 1},
            {"disease": "交感神经型颈椎病", "hit": 1},
            {"disease": "产后目病", "hit": 1},
        ]
    )
    assert _ranked(adapter, ["反复鼻出血", "两眼干涩"]) == []
    # 交集为空后立即返回，不再去查完整度/画像
    assert client.calls == [CANDIDATE_CYPHER]


def test_multi_symptom_keeps_hit_equal_to_count():
    """hit == 症状数 的共同疾病必须保留（走后续完整度/画像）。"""
    adapter, client = _adapter([{"disease": "脑炎", "hit": 2}])
    _ranked(adapter, ["头痛", "恶心"])
    assert len(client.calls) >= 1
    assert client.calls[0] == CANDIDATE_CYPHER


def test_single_symptom_is_not_filtered():
    """单症状不受交集规则影响：hit=1 照常进入后续流程。"""
    adapter, client = _adapter([{"disease": "脑出血", "hit": 1}])
    _ranked(adapter, ["反复鼻出血"])
    assert len(client.calls) >= 1


# ---------------- 2. 口语同义词 ----------------


class _NamesClient:
    """只返回名称表的替身（resolve 只需要 ALL_NAMES_CYPHERS）。"""

    def __init__(self, names: dict[str, list[str]]) -> None:
        self.names = names

    def query(self, cypher: str, parameters=None):  # noqa: ANN001
        for label, values in self.names.items():
            # ALL_NAMES_CYPHERS 形如 "MATCH (n:Disease) RETURN DISTINCT n.name AS name"
            if f":{label})" in cypher:
                return [{"name": name} for name in values]
        return []


def _resolver(**kwargs) -> GraphEntityResolver:
    names = {
        "Disease": ["难产", "高血压", "糖尿病", "脑出血"],
        "Symptom": ["两眼干涩", "鼻出血", "眼干", "发烧", "心慌", "头痛", "咽痛", "喉咙痛"],
    }
    return GraphEntityResolver(client=_NamesClient(names), **kwargs)


def test_filler_words_are_tolerated():
    """真实问句是「鼻子**还会**流血」，直接子串匹配不到「鼻子流血」。"""
    hints = _resolver().resolve(Question.of(QUESTION))
    names = [hint.name for hint in hints]
    assert "鼻出血" in names
    assert "两眼干涩" in names


def test_surface_already_a_graph_name_is_not_remapped():
    """「眼干」本身就是 Symptom 名：不得再产出「两眼干涩」造成重复实体。"""
    hints = _resolver().resolve(Question.of("眼干怎么办"))
    symptom_names = [hint.name for hint in hints if hint.type is EntityType.SYMPTOM]
    assert symptom_names == ["眼干"]


def test_alias_merged_when_canonical_already_hit():
    """图谱名直命中与口语映射指向同一 canonical 时，只保留一个实体并合并别名。"""
    hints = _resolver().resolve(Question.of("鼻子流血，鼻出血怎么回事"))
    matched = [hint for hint in hints if hint.name == "鼻出血"]
    assert len(matched) == 1
    assert "鼻子流血" in matched[0].aliases


def test_synonym_table_has_no_duplicate_or_dead_mapping():
    """评审 §4.1：surface 不能是图谱名，target 必须来自白名单里的真实节点。"""
    assert "发烧" not in SYMPTOM_SYNONYMS  # 发烧本身是 Symptom 名
    assert "眼干" not in SYMPTOM_SYNONYMS
    assert "流鼻血" not in SYMPTOM_SYNONYMS
    for targets in SYMPTOM_SYNONYMS.values():
        assert all(target in {"咽痛", "喉咙痛", "两眼干涩", "鼻出血"} for target in targets)


def test_multi_symptom_entities_are_distinct_types():
    """两症状命中后是两个 Symptom 实体，触发多症状交集分支而非单症状路径。"""
    hints = _resolver().resolve(Question.of(QUESTION))
    symptoms = [hint for hint in hints if hint.type is EntityType.SYMPTOM]
    assert {hint.name for hint in symptoms} == {"鼻出血", "两眼干涩"}


def test_subgraph_entities_merge_alias_subject():
    """规则识别的 subject 是口语（眼睛发涩），实体解析给的是真名（两眼干涩）：
    两者是同一症状，子图根实体必须归并成一个，否则会被当成"多症状"求空交集。"""
    from contexts.medical_qa.application.graph import _subgraph_entities
    from contexts.medical_qa.domain.enums import QueryType
    from contexts.medical_qa.domain.value_objects import Intent

    subject = HealthEntity("眼睛发涩", EntityType.SYMPTOM)
    hint = HealthEntity("两眼干涩", EntityType.SYMPTOM, aliases=("眼睛发涩",))
    state = {
        "intent": Intent(query_type=QueryType.SYMPTOM_DISEASES, subject=subject),
        "entity_hints": (hint,),
    }
    entities = _subgraph_entities(state)  # type: ignore[arg-type]
    assert [entity.name for entity in entities] == ["两眼干涩"]


# ---------------- 3. 闸门：指向主体 / 降级 ----------------


def _docs(*contents: str) -> list[Evidence]:
    return [
        Evidence(
            content=content,
            source_type=SourceType.MEDICAL_DOCUMENT,
            source_name=f"文献{index}",
            score=0.9,
        )
        for index, content in enumerate(contents)
    ]


def _service(
    *,
    kg_raises: bool = False,
    doc_contents: tuple[str, ...],
    hints: tuple[HealthEntity, ...] = (),
    kg_evidence: list[Evidence] | None = None,
):
    settings = Settings(_env_file=None, LLM_API_KEY="test")
    kg = MagicMock()
    if kg_raises:
        kg.query.side_effect = RuntimeError("neo4j down")
        kg.query_subgraph.side_effect = RuntimeError("neo4j down")
    else:
        kg.query.return_value = list(kg_evidence or [])
        kg.query_subgraph.return_value = list(kg_evidence or [])
    documents = MagicMock()
    documents.search.return_value = _docs(*doc_contents)
    cache = MagicMock()
    cache.get.return_value = None
    reliability = MagicMock()
    entity_hints = MagicMock()
    entity_hints.resolve.return_value = hints
    entity_hints.known_names.return_value = ()
    return build_service(
        settings=settings,
        overrides={
            "kg": kg,
            "kg_subgraph": kg,
            "documents": documents,
            "llm": MagicMock(),
            "cache": cache,
            "reliability": reliability,
            "entity_hints": entity_hints,
            "kb_version_provider": lambda: "testkb",
        },
    )


def test_short_subject_with_irrelevant_docs_goes_no_result():
    """「头疼」只有 2 字、不满足占位符规则；旧闸门放过，现已能判无关（评审 §2.4）。"""
    service = _service(doc_contents=("脑卒中后上肢运动障碍的康复训练。",))
    answer = service.ask("头疼怎么办")
    assert answer.status is AnswerStatus.NO_RESULT
    assert answer.evidence.is_empty


def test_relevant_docs_are_untouched_even_if_subject_text_absent():
    """证据与问题有字面交集时不得清空（哪怕不指向图谱主体）。"""
    service = _service(doc_contents=("头痛的常见原因包括紧张性头痛与偏头痛。",))
    answer = service.ask("头痛怎么办")
    assert answer.status is not AnswerStatus.NO_RESULT
    assert not answer.evidence.is_empty


def test_degraded_scenario_keeps_insufficient_semantics():
    """KG 不可用时无法断言「库里真的没有」，应保留 F1 的 insufficient 语义。"""
    service = _service(kg_raises=True, doc_contents=("代谢综合征的诊断标准与干预。",))
    answer = service.ask("量子纠缠综合征怎么治疗")
    assert answer.status is AnswerStatus.INSUFFICIENT_EVIDENCE
    assert not answer.evidence.is_empty


def test_intent_kept_when_nothing_matches():
    """闸门不改意图/路由，只清证据（query_type 仍为规则识别的结果）。"""
    service = _service(doc_contents=("脑卒中后上肢运动障碍的康复训练。",))
    answer = service.ask("头疼怎么办")
    assert answer.query_type is not None
    assert answer.status is AnswerStatus.NO_RESULT


def test_multi_symptom_without_common_disease_drops_documents():
    """两个症状在库里没有共同疾病时：文献碎片不能当"组合"的依据（评审 §4.2）。"""
    service = _service(
        doc_contents=("2型糖尿病用药原则：首选二甲双胍。", "高血压患者的饮食建议。"),
        hints=(
            HealthEntity("头晕恶心", EntityType.SYMPTOM),
            HealthEntity("头晕目眩", EntityType.SYMPTOM),
        ),
    )
    answer = service.ask("头晕还恶心是怎么回事")
    assert answer.status is AnswerStatus.NO_RESULT
    assert answer.evidence.is_empty


def test_single_symptom_still_uses_relevant_documents():
    """单症状不受多症状规则影响：相关文献照常保留。"""
    service = _service(
        doc_contents=("头痛的常见原因包括紧张性头痛与偏头痛。",),
        hints=(HealthEntity("头痛", EntityType.SYMPTOM),),
    )
    answer = service.ask("头痛怎么办")
    assert answer.status is not AnswerStatus.NO_RESULT
    assert not answer.evidence.is_empty


def test_multi_symptom_degrades_to_documents_when_graph_unavailable():
    """图谱不可用时无法断言"没有共同疾病"，应保留文献兜底（F1 语义）。"""
    service = _service(
        kg_raises=True,
        doc_contents=("发热伴咳嗽常见于呼吸道感染。",),
        hints=(
            HealthEntity("发烧", EntityType.SYMPTOM),
            HealthEntity("咳嗽", EntityType.SYMPTOM),
        ),
    )
    answer = service.ask("发烧咳嗽怎么回事")
    assert not answer.evidence.is_empty
    assert answer.degraded is True

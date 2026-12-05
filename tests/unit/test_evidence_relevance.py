"""相关依据闸门（2026-12-05）：无关召回不得当依据展示。

真实案例：问「鼻子还会流血眼睛发涩怎么回事？应该吃什么药」，库里只有糖尿病/
高血压文献（BM25 被"药/什么"拉进来），系统却把这些当依据列出，还写了
"现有依据讲的是什么"。修复后：判为无相关依据 → 直接 no_result 文案、证据为空。
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from config.settings import Settings
from contexts.medical_qa.composition import build_service
from contexts.medical_qa.domain.entities import NO_RESULT_TEXT
from contexts.medical_qa.domain.enums import (
    AnswerStatus,
    EntityType,
    SourceType,
)
from contexts.medical_qa.domain.evidence_relevance import (
    VERDICT_NONE,
    VERDICT_RELEVANT,
    VERDICT_UNKNOWN,
    judge_evidence_relevance,
    subject_is_placeholder,
)
from contexts.medical_qa.domain.value_objects import Evidence, EvidenceBundle, HealthEntity

pytestmark = pytest.mark.unit

QUESTION = "鼻子还会流血眼睛发涩怎么回事？应该吃什么药"

_IRRELEVANT = (
    "2型糖尿病用药原则：首选二甲双胍，需监测肾功能。",
    "饮用水中微量元素与高血压的关系研究。",
    "酒精对肠道菌群的影响。",
    "糖尿病并发症的筛查建议。",
    "H型高血压患者睡眠质量调查。",
)


def _docs(*contents: str) -> EvidenceBundle:
    bundle = EvidenceBundle()
    for index, content in enumerate(contents):
        bundle.add(
            Evidence(
                content=content,
                source_type=SourceType.MEDICAL_DOCUMENT,
                source_name=f"文献{index}",
                locator=f"第{index + 1}页",
                score=0.9 - index * 0.05,
            )
        )
    return bundle


def _kg(content: str = "难产的常见症状包括宫缩乏力", entity: str = "难产") -> Evidence:
    return Evidence(
        content=content,
        source_type=SourceType.KNOWLEDGE_GRAPH,
        source_name="知识图谱/Disease",
        score=1.0,
        metadata={"entity": entity},
    )


# ---------------- 模块级判定 ----------------


def test_irrelevant_documents_are_rejected():
    """本例：5 条糖尿病/高血压文献与「鼻子流血+眼涩」无任何交集 → none。"""
    result = judge_evidence_relevance(_docs(*_IRRELEVANT), QUESTION)
    assert result.verdict == VERDICT_NONE
    assert result.kept.is_empty
    assert result.matched == 0


def test_synonym_rewording_is_not_rejected():
    """「鼻子流血」↔「反复鼻出血」字面不同，但共享 鼻/血 → 必须判相关（不误杀）。"""
    bundle = _docs("反复鼻出血常见于鼻部局部病变，也可由高血压等全身因素引起。")
    result = judge_evidence_relevance(bundle, QUESTION)
    assert result.verdict == VERDICT_RELEVANT
    assert result.matched == 1


def test_matching_documents_are_kept():
    bundle = _docs("高血压患者的日常饮食应注意低盐低脂。")
    result = judge_evidence_relevance(bundle, "高血压日常注意什么")
    assert result.verdict == VERDICT_RELEVANT
    assert result.matched == 1


def test_kg_evidence_survives_irrelevant_documents():
    """图谱证据是以主体为参数查出来的，文献全不相关时只保留图谱，不判"没查到"。"""
    bundle = EvidenceBundle()
    bundle.add(_kg())
    bundle.extend(_docs(*_IRRELEVANT).items)
    result = judge_evidence_relevance(bundle, "难产有哪些症状")
    assert result.verdict == VERDICT_RELEVANT
    assert [item.source_type for item in result.kept.items] == [SourceType.KNOWLEDGE_GRAPH]


def test_only_kg_evidence_is_unknown():
    bundle = EvidenceBundle()
    bundle.add(_kg())
    result = judge_evidence_relevance(bundle, "难产有哪些症状")
    assert result.verdict == VERDICT_UNKNOWN
    assert len(result.kept) == 1


def test_greeting_has_no_verdict():
    assert judge_evidence_relevance(_docs(*_IRRELEVANT), "你好").verdict == VERDICT_UNKNOWN


def test_empty_evidence_is_unknown():
    assert judge_evidence_relevance(EvidenceBundle(), QUESTION).verdict == VERDICT_UNKNOWN


# ---------------- 占位主体识别 ----------------


def test_question_fragment_subject_is_placeholder():
    """规则识别没认出实体时会把问句截一段当主体（本例就是）。"""
    subject = HealthEntity("鼻子还会流血眼睛发涩什么", EntityType.UNKNOWN)
    assert subject_is_placeholder(subject, QUESTION) is True


@pytest.mark.parametrize(
    ("name", "question"),
    [
        ("低钙血症", "低钙血症看什么科"),
        ("难产", "难产有哪些症状"),
        ("豆腐", "豆腐推荐给哪些疾病"),
        ("高血压", "高血压的研究进展有哪些"),
    ],
)
def test_real_entities_are_not_placeholder(name: str, question: str):
    assert subject_is_placeholder(HealthEntity(name, EntityType.DISEASE), question) is False


def test_empty_subject_is_placeholder():
    assert subject_is_placeholder(HealthEntity("", EntityType.UNKNOWN), QUESTION) is True


# ---------------- 编排：无相关依据 → no_result 且不调 LLM ----------------


def _service():
    settings = Settings(_env_file=None, LLM_API_KEY="test")
    kg = MagicMock()
    kg.query.return_value = []
    documents = MagicMock()
    documents.search.return_value = list(_docs(*_IRRELEVANT).items)
    llm = MagicMock()
    llm.chat.return_value = "不应被调用"
    cache = MagicMock()
    cache.get.return_value = None
    reliability = MagicMock()
    entity_hints = MagicMock()
    entity_hints.resolve.return_value = ()
    entity_hints.known_names.return_value = ()
    service = build_service(
        settings=settings,
        overrides={
            "kg": kg,
            "documents": documents,
            "llm": llm,
            "cache": cache,
            "reliability": reliability,
            "entity_hints": entity_hints,
            "kb_version_provider": lambda: "testkb",
        },
    )
    return service, llm, cache, documents


def test_no_relevant_evidence_short_circuits_without_llm():
    service, llm, _cache, documents = _service()
    answer = service.ask(QUESTION)

    assert documents.search.called
    assert not llm.chat.called, "无关依据不应交给模型去编「现有依据讲的是什么」"
    assert answer.status is AnswerStatus.NO_RESULT
    assert answer.reliability.value == "unsupported"
    assert answer.evidence.is_empty, "无关依据不得回传给前端"
    assert answer.text == NO_RESULT_TEXT
    assert answer.degraded is False, "「没查到相关依据」不是服务降级"


def test_no_relevant_result_is_not_cached():
    service, _llm, cache, _docs_store = _service()
    service.ask(QUESTION)
    cache.set.assert_not_called()

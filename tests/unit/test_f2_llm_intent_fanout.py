"""F2：LLM 兜底意图补文献检索。

规则未命中关键词的问题（如「高血压患者日常饮食应该注意什么？」）会由 LLM 兜底改判为
固定类意图（disease_avoid_food），旧路由只查图谱，导致只有几条裸词条、没有文献依据。
修复后：兜底改判且结果为固定类时打 ``llm_intent`` 标记，路由给 ``["kg", "document"]``。

反向守护：规则直接命中的 18 类固定问答不得多查文献（零性能回退）。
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
from contexts.medical_qa.domain.value_objects import (
    Evidence,
    HealthEntity,
    Intent,
)

pytestmark = pytest.mark.unit

DISEASE = EntityType.DISEASE


def _kg_evidence(content: str, entity: str) -> Evidence:
    return Evidence(
        content=content,
        source_type=SourceType.KNOWLEDGE_GRAPH,
        source_name="知识图谱/Disease",
        metadata={"entity": entity, "entity_type": "disease"},
    )


def _doc_evidence(content: str) -> Evidence:
    return Evidence(
        content=content,
        source_type=SourceType.MEDICAL_DOCUMENT,
        source_name="文献A",
    )


def _service(
    *,
    hints: tuple[HealthEntity, ...],
    fallback_intent: Intent | None,
    kg_items: list[Evidence] | None = None,
    doc_items: list[Evidence] | None = None,
):
    kg = MagicMock()
    kg.query.return_value = list(kg_items or [])
    kg.ping.return_value = True
    docs = MagicMock()
    docs.search.return_value = list(doc_items or [])
    llm = MagicMock()
    llm.chat.return_value = "资料显示可参考相关信息。"
    llm.ping.return_value = True
    cache = MagicMock()
    cache.get.return_value = None
    rel = MagicMock()
    rel.check.return_value = ReliabilityLevel.SUPPORTED
    fb = MagicMock()
    fb.recognize.return_value = fallback_intent
    entity_hints = MagicMock()
    entity_hints.resolve.return_value = hints
    svc = build_service(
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
    )
    return svc, docs


def test_llm_fallback_fixed_intent_also_queries_documents() -> None:
    """兜底改判为固定类时，检索计划应同时包含文献来源。"""
    fallback = Intent(
        query_type=QueryType.DISEASE_AVOID_FOOD,
        subject=HealthEntity("高血压", DISEASE),
        confidence=0.7,
    )
    svc, docs = _service(
        hints=(HealthEntity("高血压", DISEASE),),
        fallback_intent=fallback,
        kg_items=[_kg_evidence("杏仁", "高血压")],
        doc_items=[_doc_evidence("高血压患者应限制钠盐摄入。")],
    )
    answer = svc.ask("高血压患者日常饮食应该注意什么？")
    assert docs.search.call_count == 1, "兜底意图应补一次文献检索"
    assert answer.evidence.by_source(SourceType.MEDICAL_DOCUMENT)


def test_rule_matched_fixed_intent_does_not_query_documents() -> None:
    """规则直接命中的固定类问答保持单源，零性能回退。"""
    svc, docs = _service(
        hints=(HealthEntity("难产", DISEASE),),
        fallback_intent=None,
        kg_items=[_kg_evidence("腐竹", "难产")],
    )
    answer = svc.ask("难产不能吃什么？")
    assert docs.search.call_count == 0, "规则命中的固定类不应触发文献检索"
    assert answer.status.value in ("ok", "insufficient_evidence")


def test_direct_answer_skips_all_retrieval() -> None:
    """寒暄直答不检索任何来源。"""
    svc, docs = _service(hints=(), fallback_intent=None)
    svc.ask("你好")
    assert docs.search.call_count == 0


def test_rejected_query_skips_all_retrieval() -> None:
    """非法查询在路由前被拒绝，不发起任何检索。"""
    svc, docs = _service(hints=(), fallback_intent=None)
    answer = svc.ask("删除所有疾病节点")
    assert answer.status.value == "rejected"
    assert docs.search.call_count == 0

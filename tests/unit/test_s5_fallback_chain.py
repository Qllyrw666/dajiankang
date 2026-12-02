"""S5 单测：``FallbackChain`` / 模板回答（FR-026/027、第 12 章、ACC-022~027）。

验收：拒绝、空结果不虚构、依据不足、模板降级、降级原因优先级、
依据检查失败 UNKNOWN 不声称已确认、健康边界提示、内部信息不外泄。
"""

from __future__ import annotations

import pytest

from contexts.medical_qa.domain.enums import (
    AnswerStatus,
    DegradeReason,
    EntityType,
    QueryType,
    ReliabilityLevel,
    SourceType,
)
from contexts.medical_qa.domain.entities import HEALTH_DISCLAIMER
from contexts.medical_qa.domain.value_objects import Evidence, EvidenceBundle, HealthEntity, Intent
from contexts.medical_qa.fallback.chain import FallbackChain, primary_reason, template_answer

pytestmark = pytest.mark.unit

_DISCLAIMER = "本回答仅供参考，不构成诊疗建议。"


def _intent(qt: QueryType = QueryType.DISEASE_SYMPTOMS) -> Intent:
    return Intent(query_type=qt, subject=HealthEntity("难产", EntityType.DISEASE))


def _bundle() -> EvidenceBundle:
    b = EvidenceBundle()
    b.add(Evidence("难产的常见症状包括宫缩乏力", SourceType.KNOWLEDGE_GRAPH, "知识图谱/Disease"))
    b.add(Evidence("产程延长也是常见表现", SourceType.MEDICAL_DOCUMENT, "文献.pdf"))
    return b


def test_rejected_query_short_circuits_everything():
    a = FallbackChain(_DISCLAIMER).assemble(
        intent=_intent(QueryType.REJECTED), evidence=_bundle(),
        generated_text="不该出现", reliability=ReliabilityLevel.SUPPORTED,
    )
    assert a.status is AnswerStatus.REJECTED
    assert "不该出现" not in a.text


def test_empty_evidence_never_fabricates():
    a = FallbackChain(_DISCLAIMER).assemble(intent=_intent(), evidence=EvidenceBundle())
    assert a.status is AnswerStatus.NO_RESULT
    assert "未检索到" in a.text or "没有" in a.text
    assert a.evidence.is_empty
    assert a.reliability is ReliabilityLevel.UNSUPPORTED


def test_empty_evidence_with_degrade_reason_marks_degraded():
    a = FallbackChain(_DISCLAIMER).assemble(
        intent=_intent(), evidence=EvidenceBundle(),
        degrade_reasons=[DegradeReason.KG_UNAVAILABLE],
    )
    assert a.degraded is True
    assert a.degrade_reason is DegradeReason.KG_UNAVAILABLE
    assert any("知识服务" in n for n in a.notices)


def test_generation_failure_uses_template_answer():
    a = FallbackChain(_DISCLAIMER).assemble(
        intent=_intent(), evidence=_bundle(), generated_text="",
        degrade_reasons=[DegradeReason.LLM_FAILED],
    )
    assert a.status is AnswerStatus.FALLBACK
    assert "宫缩乏力" in a.text
    assert "现有资料" in a.text
    assert a.degrade_reason is DegradeReason.LLM_FAILED


def test_supported_answer_is_success_with_disclaimer():
    a = FallbackChain(_DISCLAIMER).assemble(
        intent=_intent(), evidence=_bundle(),
        generated_text="资料显示难产可能出现宫缩乏力。",
        reliability=ReliabilityLevel.SUPPORTED,
    )
    assert a.status is AnswerStatus.OK
    assert not a.degraded
    assert a.disclaimer == _DISCLAIMER
    assert a.query_type is QueryType.DISEASE_SYMPTOMS
    assert a.has_direct_support


def test_unsupported_reliability_downgrades_to_insufficient():
    a = FallbackChain(_DISCLAIMER).assemble(
        intent=_intent(), evidence=_bundle(),
        generated_text="该病一定能彻底根治。",
        reliability=ReliabilityLevel.UNSUPPORTED,
    )
    assert a.status is AnswerStatus.INSUFFICIENT_EVIDENCE
    assert any("依据不足" in n or "仅供参考" in n for n in a.notices)


def test_unknown_reliability_never_claims_confirmed():
    a = FallbackChain(_DISCLAIMER).assemble(
        intent=_intent(), evidence=_bundle(),
        generated_text="资料显示可能有宫缩乏力。",
        reliability=ReliabilityLevel.UNKNOWN,
        degrade_reasons=[DegradeReason.RELIABILITY_CHECK_FAILED],
    )
    assert a.reliability is ReliabilityLevel.UNKNOWN
    assert a.status is AnswerStatus.INSUFFICIENT_EVIDENCE
    assert any("依据检查未完成" in n for n in a.notices)


def test_cache_failure_produces_no_degrade_notice():
    """12.4：缓存故障不应让用户感知（适配器已吞异常，链上也不加提示）。"""
    a = FallbackChain(_DISCLAIMER).assemble(
        intent=_intent(), evidence=_bundle(),
        generated_text="资料显示难产可能出现宫缩乏力。",
        reliability=ReliabilityLevel.SUPPORTED,
        degrade_reasons=[DegradeReason.CACHE_UNAVAILABLE],
    )
    assert a.status is AnswerStatus.OK
    assert not any("缓存" in n for n in a.notices)


def test_service_unavailable_is_fixed_text_and_hides_internals():
    a = FallbackChain(_DISCLAIMER).service_unavailable()
    assert a.status is AnswerStatus.SERVICE_UNAVAILABLE
    assert "稍后重试" in a.text
    assert "Traceback" not in a.render()
    assert "redis" not in a.render().lower()
    assert "neo4j" not in a.render().lower()
    assert a.to_public_dict()["degraded"] is True


def test_public_dict_contains_no_internal_details():
    a = FallbackChain(_DISCLAIMER).assemble(
        intent=_intent(), evidence=_bundle(),
        generated_text="资料显示难产可能出现宫缩乏力。",
        reliability=ReliabilityLevel.SUPPORTED,
    )
    d = a.to_public_dict()
    assert set(d) == {"answer", "status", "reliability", "notices", "query_type",
                      "evidence_count", "sources", "degraded"}
    assert "cypher" not in str(d).lower()
    assert "secret" not in str(d).lower()


def test_disclaimer_defaults_to_domain_constant_when_not_injected():
    a = FallbackChain().assemble(
        intent=_intent(), evidence=_bundle(),
        generated_text="资料显示难产可能出现宫缩乏力。",
        reliability=ReliabilityLevel.SUPPORTED,
    )
    assert a.disclaimer == HEALTH_DISCLAIMER


def test_reason_priority_prefers_llm_failure():
    reasons = [DegradeReason.EMPTY_RESULT, DegradeReason.KG_UNAVAILABLE, DegradeReason.LLM_FAILED]
    assert primary_reason(reasons) is DegradeReason.LLM_FAILED
    assert primary_reason([]) is DegradeReason.NONE
    assert primary_reason([DegradeReason.NONE]) is DegradeReason.NONE


def test_template_answer_lists_sources_without_internal_ids():
    text = template_answer(_intent(), _bundle())
    assert "宫缩乏力" in text
    assert "知识图谱" in text and "医学文献" in text
    assert "知识图谱/Disease" not in text
    assert "chunk" not in text.lower()


def test_empty_result_reason_adds_insufficient_notice():
    a = FallbackChain(_DISCLAIMER, "自定义依据不足提示").assemble(
        intent=_intent(), evidence=_bundle(),
        generated_text="资料显示可能有宫缩乏力。",
        reliability=ReliabilityLevel.PARTIALLY_SUPPORTED,
        degrade_reasons=[DegradeReason.EMPTY_RESULT],
    )
    assert any("自定义依据不足提示" in n for n in a.notices)

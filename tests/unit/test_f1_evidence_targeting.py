"""F1：证据指向性判定回归用例。

覆盖 ``domain.evidence_rules.evidence_targets_subject`` 的四级判定与两条关键反例：
- 图谱证据 content 是裸词条、只有 ``metadata["entity"]`` 含主体名时**不得**被降级
  （防止有人把判定改回 content-only）；
- 长主体名（如「量子纠缠综合征」）**不得**因 2 字切窗命中「代谢综合征」文献。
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
from contexts.medical_qa.domain.value_objects import (
    Evidence,
    EvidenceBundle,
    HealthEntity,
)

pytestmark = pytest.mark.unit

DISEASE = EntityType.DISEASE


def _bundle(*items: Evidence) -> EvidenceBundle:
    bundle = EvidenceBundle()
    for item in items:
        bundle.add(item)
    return bundle


def _kg(content: str, entity: str) -> Evidence:
    """图谱证据：content 是裸词条，主体名在 metadata["entity"]。"""
    return Evidence(
        content=content,
        source_type=SourceType.KNOWLEDGE_GRAPH,
        source_name="知识图谱/Disease",
        locator="no_eat",
        metadata={"entity": entity, "entity_type": "disease"},
    )


def _doc(content: str) -> Evidence:
    return Evidence(
        content=content,
        source_type=SourceType.MEDICAL_DOCUMENT,
        source_name="文献A",
        locator="第1页/块1",
    )


def test_unidentified_subject_skips_judgement() -> None:
    """主体未识别时不做判断，避免把开放式问答误降级。"""
    bundle = _bundle(_doc("代谢综合征的诊断标准"))
    assert evidence_targets_subject(bundle, HealthEntity("", EntityType.UNKNOWN)) is True


def test_empty_evidence_skips_judgement() -> None:
    """空证据由 chain 的 no_result 分支处理，指向性判定不介入。"""
    assert evidence_targets_subject(EvidenceBundle(), HealthEntity("难产", DISEASE)) is True


def test_kg_evidence_with_bare_content_is_not_downgraded() -> None:
    """守护用例：图谱证据只有 metadata.entity 命中时必须判为指向。

    防止指向性判定被改回「只看 content」——图谱 content 是裸词条（「腐竹」），
    改回 content-only 会把全部图谱答案误杀成 insufficient_evidence。
    """
    bundle = _bundle(_kg("腐竹", "难产"))
    assert evidence_targets_subject(bundle, HealthEntity("难产", DISEASE)) is True


def test_content_contains_full_subject_name() -> None:
    """文献证据正文含主体全名即视为指向。"""
    bundle = _bundle(_doc("高血压患者的日常饮食应控制钠盐摄入。"))
    assert evidence_targets_subject(bundle, HealthEntity("高血压", DISEASE)) is True


def test_explicit_alias_in_content() -> None:
    """显式别名命中视为指向（别名由实体解析器提供，当前为空，属预留通道）。"""
    subject = HealthEntity("高血压病", DISEASE, aliases=("高血压",))
    bundle = _bundle(_doc("高血压患者应限制饮酒。"))
    assert evidence_targets_subject(bundle, subject) is True


def test_metadata_entity_superset_matches_subject() -> None:
    """metadata.entity 比主体名更长（如「高血压病」）也视为同一实体。"""
    bundle = _bundle(_kg("杏仁", "高血压病"))
    assert evidence_targets_subject(bundle, HealthEntity("高血压", DISEASE)) is True


def test_long_subject_is_not_matched_by_two_char_window() -> None:
    """关键反例：不得用 2 字切窗，「量子纠缠综合征」不得命中「代谢综合征」。"""
    bundle = _bundle(_doc("代谢综合征的诊断标准与干预方案。"))
    assert evidence_targets_subject(bundle, HealthEntity("量子纠缠综合征", DISEASE)) is False


def test_irrelevant_documents_do_not_target_subject() -> None:
    """文献与主体完全无关时判定为不指向。"""
    bundle = _bundle(
        _doc("儿童青少年体重管理与营养干预。"),
        _doc("强迫症的认知行为治疗效果。"),
    )
    assert evidence_targets_subject(bundle, HealthEntity("量子纠缠综合征", DISEASE)) is False


def test_single_char_alias_is_ignored() -> None:
    """单字别名几乎必然误命中，应被丢弃。"""
    subject = HealthEntity("高血压", DISEASE, aliases=("血",))
    bundle = _bundle(_doc("血液检查提示轻度升高。"))
    assert evidence_targets_subject(bundle, subject) is False


def _service(doc_texts: list[str], llm_text: str, hints: tuple[HealthEntity, ...]):
    docs_items = [_doc(t) for t in doc_texts]
    kg = MagicMock()
    kg.query.return_value = []
    kg.ping.return_value = True
    docs = MagicMock()
    docs.search.return_value = docs_items
    llm = MagicMock()
    llm.chat.return_value = llm_text
    llm.ping.return_value = True
    cache = MagicMock()
    cache.get.return_value = None
    rel = MagicMock()
    rel.check.return_value = ReliabilityLevel.SUPPORTED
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
    )


def test_service_marks_unrelated_evidence_as_insufficient() -> None:
    """端到端：依据检查说 SUPPORTED，但证据不指向主体时必须降为 insufficient_evidence。"""
    svc = _service(
        ["代谢综合征的诊断标准与干预方案。"],
        "资料显示代谢综合征的诊断标准与干预方案。",
        hints=(HealthEntity("量子纠缠综合征", DISEASE),),
    )
    answer = svc.ask("量子纠缠综合征怎么治疗？")
    assert answer.status.value == "insufficient_evidence"
    assert answer.notices, "依据不足时必须给出用户可见提示"
    assert answer.query_type is QueryType.DISEASE_TREATMENT


def test_service_keeps_ok_when_kg_evidence_targets_subject() -> None:
    """回归：图谱证据指向主体时，正常回答仍为 ok（不得因 F1 误杀）。"""
    kg_items = [_kg("乏力", "难产")]
    kg = MagicMock()
    kg.query.return_value = kg_items
    kg.ping.return_value = True
    docs = MagicMock()
    docs.search.return_value = []
    llm = MagicMock()
    llm.chat.return_value = "资料显示难产可表现为乏力。"
    llm.ping.return_value = True
    cache = MagicMock()
    cache.get.return_value = None
    rel = MagicMock()
    rel.check.return_value = ReliabilityLevel.SUPPORTED
    fb = MagicMock()
    fb.recognize.return_value = None
    entity_hints = MagicMock()
    entity_hints.resolve.return_value = (HealthEntity("难产", DISEASE),)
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
    answer = svc.ask("难产有哪些症状？")
    assert answer.status.value == "ok"


def _service_with_failing_kg(doc_texts: list[str], llm_text: str):
    docs = MagicMock()
    docs.search.return_value = [_doc(t) for t in doc_texts]
    kg = MagicMock()
    kg.query.side_effect = RuntimeError("kg down")
    kg.ping.return_value = False
    llm = MagicMock()
    llm.chat.return_value = llm_text
    llm.ping.return_value = True
    cache = MagicMock()
    cache.get.return_value = None
    rel = MagicMock()
    rel.check.return_value = ReliabilityLevel.SUPPORTED
    fb = MagicMock()
    fb.recognize.return_value = None
    entity_hints = MagicMock()
    entity_hints.resolve.return_value = (HealthEntity("难产", DISEASE),)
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
    )


def test_degraded_undirected_evidence_is_insufficient() -> None:
    """降级（图谱故障）转文献，但文献不指向主体时，状态必须是 insufficient_evidence。"""
    svc = _service_with_failing_kg(
        ["文献资料显示：规律作息、均衡饮食与适度运动有助于改善整体健康状态。"],
        "文献资料显示：规律作息、均衡饮食与适度运动有助于改善整体健康状态。",
    )
    answer = svc.ask("难产有哪些症状？")
    assert answer.status.value == "insufficient_evidence"
    assert answer.degraded is True
    assert answer.notices, "降级 + 依据不足必须给出用户可见提示"


def test_degraded_directed_evidence_stays_ok() -> None:
    """降级转文献但文献确实指向主体时，仍应为 ok（不得把降级场景一律压死）。"""
    svc = _service_with_failing_kg(
        ["难产常见症状包括宫缩乏力、产程延长。"],
        "资料显示难产常见症状包括宫缩乏力、产程延长。",
    )
    answer = svc.ask("难产有哪些症状？")
    assert answer.status.value == "ok"
    assert answer.degraded is True

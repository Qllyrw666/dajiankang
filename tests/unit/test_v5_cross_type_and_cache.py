"""v5 单测：跨类型短路、缓存版本（批次 0/1a 的编排侧断言）。

- "发烧吃什么药"：主体是发热(Symptom)，18 类模板必然查空 → 必须跳过图谱查询；
- "高血压吃什么药"：主体与期望类型一致 → 仍走一次图谱（反向守护）；
- 缓存 key：pipeline_version 为空时保持旧格式，非空时插在 kb_version 之后。
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from contexts.medical_qa.application.graph import QAService, make_cache_key
from contexts.medical_qa.application.state import QADependencies
from contexts.medical_qa.domain.enums import EntityType, QueryType, ReliabilityLevel, SourceType
from contexts.medical_qa.domain.value_objects import Evidence, HealthEntity

pytestmark = pytest.mark.unit


def _service(hints: tuple[HealthEntity, ...]):
    kg = MagicMock()
    kg.query.return_value = []
    kg.ping.return_value = True
    docs = MagicMock()
    docs.search.return_value = [
        Evidence(
            "发热多由病毒性上呼吸道感染引起，注意休息与补水",
            SourceType.MEDICAL_DOCUMENT,
            "文献A",
            score=0.03,
        )
    ]
    docs.ping.return_value = True
    llm = MagicMock()
    llm.chat.return_value = "发热常见于上呼吸道感染，注意休息。"
    llm.ping.return_value = True
    cache = MagicMock()
    cache.get.return_value = None
    cache.ping.return_value = True
    reliability = MagicMock()
    reliability.check.return_value = ReliabilityLevel.SUPPORTED
    intent_fb = MagicMock()
    intent_fb.recognize.return_value = None
    entity_hints = MagicMock()
    entity_hints.resolve.return_value = hints

    deps = QADependencies(
        kg=kg,
        documents=docs,
        llm=llm,
        cache=cache,
        reliability=reliability,
        intent_fallback=intent_fb,
        entity_hints=entity_hints,
        kb_version_provider=lambda: "kbv1",
        cache_key_prefix="test:",
    )
    return QAService(deps), kg, docs


def test_cross_type_skips_fixed_template_query() -> None:
    hints = (HealthEntity("发热", EntityType.SYMPTOM, aliases=("发烧",)),)
    service, kg, docs = _service(hints)
    answer = service.ask("发烧吃什么药")
    assert answer.query_type is QueryType.DISEASE_DRUGS
    assert kg.query.call_count == 0, "症状主体查 Disease 模板必然为空，应直接跳过"
    assert docs.search.call_count == 1, "跳过图谱后仍必须查文献"


def test_disease_subject_still_queries_graph() -> None:
    hints = (HealthEntity("高血压", EntityType.DISEASE),)
    service, kg, docs = _service(hints)
    kg.query.return_value = [
        Evidence("硝苯地平", SourceType.KNOWLEDGE_GRAPH, "知识图谱/Disease", score=1.0)
    ]
    answer = service.ask("高血压吃什么药")
    assert answer.query_type is QueryType.DISEASE_DRUGS
    assert kg.query.call_count == 1
    assert docs.search.call_count == 0


def test_cache_key_keeps_legacy_format_when_version_empty() -> None:
    assert make_cache_key("q", "v1", "p:") == make_cache_key("q", "v1", "p:", "")
    assert make_cache_key("q", "v1", "p:").startswith("p:v1:")


def test_cache_key_appends_pipeline_version_after_kb_version() -> None:
    key = make_cache_key("q", "v1", "p:", "abcd1234")
    assert key.startswith("p:v1:abcd1234:")

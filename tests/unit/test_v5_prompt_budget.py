"""v5 单测：证据简报与 prompt 预算（回答形态改造的管线侧）。

只测**管线行为**（离线可测），不测文本质量：
- 图谱与文献必须都能进 prompt（知识图谱 1.0 分会把文献挤掉的旧问题）；
- 预算上限生效；单条截断；
- 不输出内部来源标识（``知识图谱/Disease`` 这类）；
- prompt 必须含"不得 / 编造 / 简洁"三项约束（既有契约）。
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from contexts.medical_qa.application.answer_generator import (
    ANSWER_SYSTEM,
    EVIDENCE_CHAR_BUDGET,
    MAX_ITEM_CHARS,
    GroundedAnswerGenerator,
)
from contexts.medical_qa.domain.enums import EntityType, QueryType, SourceType
from contexts.medical_qa.domain.value_objects import Evidence, EvidenceBundle, HealthEntity, Intent

pytestmark = pytest.mark.unit


def _intent() -> Intent:
    return Intent(
        query_type=QueryType.DISEASE_SYMPTOMS,
        subject=HealthEntity("难产", EntityType.DISEASE),
    )


def _bundle(kg_count: int = 10, doc_count: int = 10) -> EvidenceBundle:
    bundle = EvidenceBundle()
    for i in range(kg_count):
        bundle.add(Evidence(f"图谱事实{i}：难产的常见表现", SourceType.KNOWLEDGE_GRAPH, "知识图谱/Disease", score=1.0))
    for i in range(doc_count):
        bundle.add(Evidence(f"文献段落{i}：难产的临床处理", SourceType.MEDICAL_DOCUMENT, "文献.pdf", score=0.02))
    return bundle


def _user(bundle: EvidenceBundle | None = None) -> tuple[str, str]:
    llm = MagicMock()
    llm.chat.return_value = "回答"
    GroundedAnswerGenerator(llm).generate("难产有哪些症状", _intent(), bundle or _bundle())
    system, user = llm.chat.call_args.args
    return system, user


def test_both_sources_reach_the_prompt() -> None:
    _, user = _user()
    assert "【图谱】" in user
    assert "【文献】" in user, "知识图谱满分证据不得把文献全部挤掉"


def test_prompt_has_no_internal_source_identifier() -> None:
    _, user = _user()
    assert "知识图谱/" not in user


def test_prompt_keeps_contract_words_and_question_type() -> None:
    system, user = _user()
    assert system == ANSWER_SYSTEM
    assert "不得" in system and "编造" in system and "简洁" in system
    assert "疾病—症状" in user


def test_budget_and_item_truncation() -> None:
    bundle = EvidenceBundle()
    for i in range(30):
        bundle.add(Evidence("长" * 900, SourceType.TEMPLATE, score=30 - i))
    _, user = _user(bundle)
    assert "长" * (MAX_ITEM_CHARS + 1) not in user
    assert len(user) <= EVIDENCE_CHAR_BUDGET + 500


def test_no_more_than_twenty_items() -> None:
    _, user = _user()
    assert "21." not in user

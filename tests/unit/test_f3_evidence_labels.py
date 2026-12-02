"""F3：证据关系语义渲染（locator → 中文标签）。

真实缺陷：图谱只返回裸词条（「腐竹」），生成模型不知道这是「忌吃」关系，产出
「资料列出了腐竹，但未说明是否可以吃」的自相矛盾答复。修复后 prompt 与模板降级
都会渲染出「（忌吃）腐竹」。
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from contexts.medical_qa.application.answer_generator import GroundedAnswerGenerator
from contexts.medical_qa.domain.enums import QueryType, SourceType
from contexts.medical_qa.domain.evidence_labels import locator_label
from contexts.medical_qa.domain.value_objects import (
    Evidence,
    EvidenceBundle,
    HealthEntity,
    Intent,
    EntityType,
)
from contexts.medical_qa.fallback.chain import template_answer

pytestmark = pytest.mark.unit


def _intent() -> Intent:
    return Intent(
        query_type=QueryType.DISEASE_AVOID_FOOD,
        subject=HealthEntity("难产", EntityType.DISEASE),
    )


def _bundle() -> EvidenceBundle:
    bundle = EvidenceBundle()
    bundle.add(
        Evidence(
            content="腐竹",
            source_type=SourceType.KNOWLEDGE_GRAPH,
            source_name="知识图谱/Disease",
            locator="no_eat",
            metadata={"entity": "难产", "entity_type": "disease"},
        )
    )
    return bundle


def test_known_locator_maps_to_chinese_label() -> None:
    assert locator_label("no_eat") == "忌吃"
    assert locator_label("has_symptom") == "症状"


def test_unknown_locator_returns_empty_label() -> None:
    """未知 locator 不猜测语义。"""
    assert locator_label("some_unknown_relation") == ""
    assert locator_label("") == ""


def test_generator_prompt_renders_relation_label() -> None:
    llm = MagicMock()
    llm.chat.return_value = "资料显示难产忌吃腐竹。"
    gen = GroundedAnswerGenerator(llm)
    gen.generate("难产不能吃什么？", _intent(), _bundle())
    prompt = llm.chat.call_args.args[1]
    assert "（忌吃）腐竹" in prompt


def test_template_answer_renders_relation_label() -> None:
    text = template_answer(_intent(), _bundle())
    assert "（忌吃）腐竹" in text

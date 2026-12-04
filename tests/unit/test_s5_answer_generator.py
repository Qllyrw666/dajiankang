"""S5 单测：``GroundedAnswerGenerator``（有依据的中文回答生成）。

验收：证据为空不生成；prompt 只含证据与问题、强制不虚构；LLM 故障/空返回
抛 ``AnswerGenerationError`` 交给降级链；全部 mock，无真实 LLM 调用。
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from contexts.medical_qa.application.answer_generator import (
    ANSWER_SYSTEM,
    AnswerGenerationError,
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


def _bundle() -> EvidenceBundle:
    b = EvidenceBundle()
    b.add(Evidence("难产的常见症状包括宫缩乏力", SourceType.KNOWLEDGE_GRAPH, "知识图谱/Disease"))
    b.add(Evidence("产程延长也是常见表现", SourceType.MEDICAL_DOCUMENT, "文献.pdf"))
    return b


def test_generate_returns_llm_text():
    llm = MagicMock(); llm.chat.return_value = "资料显示难产可能出现宫缩乏力。"
    out = GroundedAnswerGenerator(llm).generate("难产有哪些症状", _intent(), _bundle())
    assert out == "资料显示难产可能出现宫缩乏力。"


def test_prompt_contains_question_evidence_and_no_fabrication_instruction():
    llm = MagicMock(); llm.chat.return_value = "回答"
    GroundedAnswerGenerator(llm).generate("难产有哪些症状", _intent(), _bundle())
    system, user = llm.chat.call_args.args
    assert system == ANSWER_SYSTEM
    assert "不得" in system and "编造" in system and "简洁" in system
    assert "难产有哪些症状" in user
    assert "疾病—症状" in user
    assert "宫缩乏力" in user
    assert "知识图谱/Disease" not in user  # 不暴露内部来源标识
    assert "api_key" not in user.lower()


def test_empty_evidence_skips_generation():
    llm = MagicMock()
    with pytest.raises(AnswerGenerationError):
        GroundedAnswerGenerator(llm).generate("问题", _intent(), EvidenceBundle())
    llm.chat.assert_not_called()


@pytest.mark.parametrize("reply", ["", "   ", None])
def test_empty_llm_reply_raises(reply):
    llm = MagicMock(); llm.chat.return_value = reply
    with pytest.raises(AnswerGenerationError):
        GroundedAnswerGenerator(llm).generate("问题", _intent(), _bundle())


def test_llm_failure_raises_generation_error():
    llm = MagicMock(); llm.chat.side_effect = RuntimeError("no llm")
    with pytest.raises(AnswerGenerationError):
        GroundedAnswerGenerator(llm).generate("问题", _intent(), _bundle())


def test_long_evidence_is_truncated():
    llm = MagicMock(); llm.chat.return_value = "回答"
    b = EvidenceBundle()
    b.add(Evidence("甲" * 900, SourceType.TEMPLATE))
    GroundedAnswerGenerator(llm).generate("问题", _intent(), b)
    user = llm.chat.call_args.args[1]
    assert "…" in user
    assert "甲" * 601 not in user       # 单条证据被截到 MAX_ITEM_CHARS
    assert len(user) < 6500             # 总预算 EVIDENCE_CHAR_BUDGET + 固定开销


def test_at_most_eight_evidence_items():
    """v5：条数上限提升到 20，但仍必须有上限（防御性截断）。"""
    llm = MagicMock(); llm.chat.return_value = "回答"
    b = EvidenceBundle()
    for i in range(30):
        b.add(Evidence(f"依据{i}", SourceType.TEMPLATE, score=30 - i))
    GroundedAnswerGenerator(llm).generate("问题", _intent(), b)
    user = llm.chat.call_args.args[1]
    assert "20." in user
    assert "21." not in user

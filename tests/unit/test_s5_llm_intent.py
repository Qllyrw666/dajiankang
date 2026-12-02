"""S5 单测：``LlmIntentRecognizer``（LLM 意图兜底）。

验收：合法输出 → Intent；不在白名单 / 无法解析 / LLM 故障 / ping 故障 → None/False；
只做兜底，绝不抛异常、绝不执行查询。全部 mock，不产生真实 LLM 调用。
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from contexts.medical_qa.domain.enums import EntityType, QueryType
from contexts.medical_qa.domain.ports import IntentRecognizerPort
from contexts.medical_qa.domain.value_objects import Question
from contexts.medical_qa.infrastructure.llm_intent import (
    ALLOWED_LLM_QUERY_TYPES,
    LlmIntentRecognizer,
)

pytestmark = pytest.mark.unit


def _recognizer(reply: str) -> LlmIntentRecognizer:
    llm = MagicMock()
    llm.chat.return_value = reply
    return LlmIntentRecognizer(llm)


def test_protocol_satisfied():
    assert isinstance(_recognizer("{}"), IntentRecognizerPort)


def test_valid_output_becomes_intent():
    r = _recognizer('{"query_type":"disease_symptoms","entity":"难产","entity_type":"disease"}')
    intent = r.recognize(Question.of("难产有什么症状"))
    assert intent is not None
    assert intent.query_type is QueryType.DISEASE_SYMPTOMS
    assert intent.subject.name == "难产"
    assert intent.subject.type is EntityType.DISEASE
    assert intent.raw_question == "难产有什么症状"
    assert 0.0 <= intent.confidence <= 1.0


def test_embedded_json_in_prose_is_parsed():
    r = _recognizer('好的，结果为 {"query_type":"open_question","entity":"","entity_type":"unknown"}')
    intent = r.recognize(Question.of("随便聊聊"))
    assert intent is not None
    assert intent.query_type is QueryType.OPEN_QUESTION
    assert not intent.subject.is_identified


def test_restricted_food_query_maps_to_restricted_relation():
    from contexts.medical_qa.domain.enums import FoodRelation
    r = _recognizer('{"query_type":"disease_avoid_food","entity":"难产","entity_type":"disease"}')
    intent = r.recognize(Question.of("难产不能吃什么"))
    assert intent is not None
    assert intent.food_relation is FoodRelation.RESTRICTED


@pytest.mark.parametrize("reply", [
    "",
    "not json",
    '{"query_type":"no_such_type","entity":"x","entity_type":"disease"}',
    '{"query_type":"delete","entity":"x"}',
    '{"entity":"x"}',
    "[]",
    '{"query_type":"disease_symptoms","entity":"x","entity_type":"bogus_type"}',
])
def test_invalid_output_returns_none(reply):
    assert _recognizer(reply).recognize(Question.of("问题")) is None


def test_llm_failure_returns_none_not_raise():
    llm = MagicMock()
    llm.chat.side_effect = RuntimeError("boom")
    assert LlmIntentRecognizer(llm).recognize(Question.of("问题")) is None


def test_ping_reflects_llm_and_swallows_failure():
    ok = MagicMock(); ok.ping.return_value = True
    bad = MagicMock(); bad.ping.side_effect = RuntimeError("boom")
    assert LlmIntentRecognizer(ok).ping() is True
    assert LlmIntentRecognizer(bad).ping() is False


def test_whitelist_contains_all_18_fixed_types_plus_two_control_types():
    fixed = {q.value for q in QueryType if q.is_fixed}
    assert len(fixed) == 18
    assert fixed <= ALLOWED_LLM_QUERY_TYPES
    assert QueryType.REJECTED.value not in ALLOWED_LLM_QUERY_TYPES
    assert QueryType.UNKNOWN.value not in ALLOWED_LLM_QUERY_TYPES


def test_question_is_passed_as_prompt_text_only():
    llm = MagicMock(); llm.chat.return_value = "{}"
    LlmIntentRecognizer(llm).recognize(Question.of("难产的症状"))
    args = llm.chat.call_args.args
    assert "难产的症状" in args[1]
    assert args[0]  # system prompt 非空

"""P0a 单测：意图兜底的「拒绝权」、回答 prompt 的依据约束、管线版本自动化。

覆盖三件事：
1. LLM 兜底不得把业务问题判成「简单问题直答」（寒暄闸门与 domain 同口径）；
2. 主体已识别时，LLM 兜底不得把问题降级成开放式（保留规则结果）；
3. 缓存版本由「回答 prompt + 意图 prompt + 检索版本 + 守卫版本」共同派生，
   改任一段都会变——只改 prompt 时旧版本号不再被复用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest

from contexts.medical_qa.application.answer_generator import ANSWER_SYSTEM, PROMPT_VERSION
from contexts.medical_qa.application.graph import QAService
from contexts.medical_qa.application.state import QADependencies
from contexts.medical_qa.application.versioning import (
    GUARD_VERSION,
    RETRIEVAL_VERSION,
    pipeline_version,
)
from contexts.medical_qa.domain.enums import EntityType, QueryType, ReliabilityLevel
from contexts.medical_qa.domain.value_objects import Evidence, HealthEntity, Intent
from contexts.medical_qa.infrastructure.llm_intent import LlmIntentRecognizer

pytestmark = pytest.mark.unit


def _recognizer(reply: str) -> LlmIntentRecognizer:
    llm = MagicMock()
    llm.chat.return_value = reply
    return LlmIntentRecognizer(llm)


def _direct_answer_reply() -> str:
    return '{"query_type":"direct_answer","entity":"","entity_type":"unknown"}'


# ---------------- 1. 直答闸门 ----------------


def test_direct_answer_rejected_for_business_question():
    """「低钙血症看什么科」这类问题被 LLM 判成直答时必须放弃兜底。"""
    intent = _recognizer(_direct_answer_reply()).recognize(
        _q("低钙血症看什么科")
    )
    assert intent is None


def test_direct_answer_rejected_for_long_greeting_prefix():
    """以寒暄开头但超长的问题不属于简单问题，同样不得直答。"""
    intent = _recognizer(_direct_answer_reply()).recognize(
        _q("你好我想问一下低钙血症看什么科")
    )
    assert intent is None


@pytest.mark.parametrize("greeting", ["你好", "您好", "谢谢", "你是谁", "hi"])
def test_direct_answer_accepted_for_short_greeting(greeting: str):
    intent = _recognizer(_direct_answer_reply()).recognize(_q(greeting))
    assert intent is not None
    assert intent.query_type is QueryType.DIRECT_ANSWER


def _q(text: str):
    from contexts.medical_qa.domain.value_objects import Question

    return Question.of(text)


# ---------------- 2. 开放式不得覆盖已识别主体 ----------------


@dataclass
class _Harness:
    """最小端口替身：只关心意图与查询类型，不产生真实外部调用。"""

    kg: Any = field(default_factory=MagicMock)
    docs: Any = field(default_factory=MagicMock)
    llm: Any = field(default_factory=MagicMock)
    cache: Any = field(default_factory=MagicMock)
    reliability: Any = field(default_factory=MagicMock)
    intent_fb: Any = field(default_factory=MagicMock)
    hints: Any = field(default_factory=MagicMock)
    subject: str = "低钙血症"

    def __post_init__(self) -> None:
        self.kg.query.return_value = [
            Evidence("低钙血症 治疗方式 补钙", source_type=_kg(), source_name="知识图谱/子图")
        ]
        self.docs.search.return_value = []
        self.llm.chat.return_value = "低钙血症的治疗方式是补钙。"
        self.cache.get.return_value = None
        self.reliability.check.return_value = ReliabilityLevel.SUPPORTED
        self.intent_fb.recognize.return_value = None
        name = self.subject

        def _resolve(question: Any) -> tuple[HealthEntity, ...]:
            text = question.normalized if hasattr(question, "normalized") else str(question)
            return (HealthEntity(name, EntityType.DISEASE),) if name in text else ()

        self.hints.resolve.side_effect = _resolve

    def service(self) -> QAService:
        return QAService(
            QADependencies(
                kg=self.kg,
                documents=self.docs,
                llm=self.llm,
                cache=self.cache,
                reliability=self.reliability,
                intent_fallback=self.intent_fb,
                entity_hints=self.hints,
                kb_version_provider=lambda: "kbv1",
                cache_key_prefix="test:",
            )
        )


def _kg():
    from contexts.medical_qa.domain.enums import SourceType

    return SourceType.KNOWLEDGE_GRAPH


def test_open_question_from_llm_is_discarded_when_subject_identified():
    """主体已识别时 LLM 把问题判成开放式 → 保留规则结果（不放弃定向回答）。"""
    h = _Harness()
    h.intent_fb.recognize.return_value = Intent(
        query_type=QueryType.OPEN_QUESTION,
        subject=HealthEntity("", EntityType.UNKNOWN),
        raw_question="低钙血症怎么处理",
    )
    answer = h.service().ask("低钙血症怎么处理")
    assert h.intent_fb.recognize.call_count == 1
    assert answer.query_type is QueryType.DISEASE_DESC


def test_open_question_from_llm_is_kept_when_no_subject():
    """无主体的开放式问题不受该规则影响（避免误伤 FR-021）。"""
    h = _Harness()
    h.subject = "不存在于问题里的词"
    h.intent_fb.recognize.return_value = Intent(
        query_type=QueryType.DISEASE_SYMPTOMS,
        subject=HealthEntity("", EntityType.UNKNOWN),
        raw_question="最近总感觉身体不舒服应该注意什么",
    )
    answer = h.service().ask("最近总感觉身体不舒服应该注意什么")
    assert answer.query_type is QueryType.DISEASE_SYMPTOMS


# ---------------- 3. prompt 与版本 ----------------


def test_prompt_no_longer_allows_filling_with_common_sense():
    assert "补充 2~3 句" not in ANSWER_SYSTEM
    assert "统一核验" not in ANSWER_SYSTEM
    # 依据约束与合同词仍在（既有用例也锁了「不得 / 编造 / 简洁」）
    assert "科室名" in ANSWER_SYSTEM and "药名" in ANSWER_SYSTEM and "检查名" in ANSWER_SYSTEM
    assert "未收录" in ANSWER_SYSTEM
    assert "不得编造" in ANSWER_SYSTEM


def test_pipeline_version_covers_every_fragment():
    base = pipeline_version(ANSWER_SYSTEM, "intent", RETRIEVAL_VERSION, GUARD_VERSION)
    assert len(base) == 8
    assert base == pipeline_version(ANSWER_SYSTEM, "intent", RETRIEVAL_VERSION, GUARD_VERSION)
    # 任一版本段变化都必须换版本号
    assert base != pipeline_version(ANSWER_SYSTEM + "x", "intent", RETRIEVAL_VERSION, GUARD_VERSION)
    assert base != pipeline_version(ANSWER_SYSTEM, "intent2", RETRIEVAL_VERSION, GUARD_VERSION)
    # 用一个与当前 RETRIEVAL_VERSION 不同的字面值，避免随版本号 bump 而失效
    assert base != pipeline_version(ANSWER_SYSTEM, "intent", "r0", GUARD_VERSION)
    assert base != pipeline_version(ANSWER_SYSTEM, "intent", RETRIEVAL_VERSION, "g2")
    # 不再是「只哈希 prompt」：避免只改意图/守卫时旧缓存继续命中
    assert base != PROMPT_VERSION

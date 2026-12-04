"""P0 §7 规则改写：R1~R6 的正例与反向守护（纯函数，零 IO）。

反向守护比正例更重要：
- ``怎么 / 为什么 / 如何`` **不是**省略标记，独立问题不得被上一轮主体污染（B3 的残留）；
- 裸省略句里的「已知实体 / 库外名词」必须判定为「新主体、不改写」（B4）；
- 改写失败（超长 / 空 / 等值）必须原样回退（B1 / A6）。
"""

from __future__ import annotations

import pytest

from contexts.medical_qa.application.conversation import (
    ELLIPSIS_MARKERS,
    FACET_WORDS,
    ConversationContext,
    ConversationTurn,
    RuleBasedRewriter,
    is_anaphora,
)
from contexts.medical_qa.domain.enums import EntityType
from contexts.medical_qa.domain.value_objects import HealthEntity

pytestmark = pytest.mark.unit

DISEASE = EntityType.DISEASE


def _context(subject: str = "高血压", turns: int = 1) -> ConversationContext:
    return ConversationContext(
        turns=tuple(
            ConversationTurn(question=f"第{i + 1}轮问题", standalone_question=f"第{i + 1}轮问题")
            for i in range(turns)
        ),
        subject=HealthEntity(subject, DISEASE),
        last_intent={"query_type": "disease_avoid_food", "confidence": 0.9},
    )


@pytest.fixture()
def rewriter() -> RuleBasedRewriter:
    return RuleBasedRewriter()


# ---------------- R2：指代用前缀判定，不枚举名词 ----------------


@pytest.mark.parametrize(
    "text",
    ["这个病", "这种病", "那个病", "该病", "此病", "上述情况", "前者", "后者", "它", "他", "她"],
)
def test_anaphora_prefix_matching(text: str) -> None:
    assert is_anaphora(text) is True


@pytest.mark.parametrize("text", ["感冒", "其他疾病", "高血压"])
def test_non_anaphora_is_not_rewritten_by_prefix(text: str) -> None:
    assert is_anaphora(text) is False


# ---------------- R3：裸省略句四分类 ----------------


def test_bare_pronoun_takes_subject(rewriter) -> None:
    outcome = rewriter.rewrite("那它呢？", _context())
    assert outcome.applied is True
    assert outcome.standalone == "高血压"
    assert outcome.bare_new_subject is False


def test_bare_facet_keeps_subject_and_canonical_phrase(rewriter) -> None:
    """信息面词要变成 domain 认得的问法，否则「饮食」会退化成疾病—描述。"""
    outcome = rewriter.rewrite("那饮食呢？", _context())
    assert outcome.applied is True
    assert outcome.standalone == "高血压 饮食建议"
    assert outcome.bare_new_subject is False, "信息面问题不继承上一轮意图"


def test_facet_words_have_canonical_phrases() -> None:
    assert "饮食" in FACET_WORDS and "忌口" in FACET_WORDS


def test_bare_known_entity_is_new_subject_not_rewritten(rewriter) -> None:
    hints = (HealthEntity("糖尿病", DISEASE),)
    outcome = rewriter.rewrite("那糖尿病呢？", _context(), hints)
    assert outcome.applied is False
    assert outcome.new_subject is True
    assert outcome.bare_new_subject is True, "已知新实体交给 inherit 继承意图"
    assert outcome.standalone == "那糖尿病呢?"  # Question.of 会把全角问号 NFKC 成半角


def test_bare_unknown_entity_is_not_rewritten(rewriter) -> None:
    """库外名词（新冠）同样不能被上一轮主体覆盖（B4）。"""
    outcome = rewriter.rewrite("那新冠呢？", _context(), ())
    assert outcome.applied is False
    assert outcome.new_subject is True
    assert outcome.bare_new_subject is True


def test_entity_name_containing_predicate_char_still_switches(rewriter) -> None:
    """v3.2：实体名里带「会/是/有/用…」不能被误判成整句（继承静默失效）。

    真实图谱里「会厌炎」既是 Disease 也是 Symptom，名字自带「会」。
    """
    hints = (HealthEntity("会厌炎", DISEASE),)
    outcome = rewriter.rewrite("那会厌炎呢？", _context(), hints)
    assert outcome.new_subject is True
    assert outcome.bare_new_subject is True, "实体名本身的判断字不应切断继承"


def test_switch_verb_marks_switch_intent(rewriter) -> None:
    """v3.2：「换成X」是显式换主体，允许继承上一轮问法。"""
    hints = (HealthEntity("糖尿病", DISEASE),)
    outcome = rewriter.rewrite("换成糖尿病", _context(), hints)
    assert outcome.new_subject is True
    assert outcome.bare_new_subject is True


def test_self_contained_question_with_entity_is_not_switch(rewriter) -> None:
    """反向守护：实体已出现在自足问句里时不标 switch（不能套上一轮药品模板）。"""
    hints = (HealthEntity("糖尿病", DISEASE),)
    outcome = rewriter.rewrite("糖尿病和高血压哪个更危险？", _context(), hints)
    assert outcome.new_subject is True
    assert outcome.bare_new_subject is False


def test_bare_marker_only_takes_subject(rewriter) -> None:
    outcome = rewriter.rewrite("还有呢？", _context())
    assert outcome.applied is True
    assert outcome.standalone == "高血压"


# ---------------- R4：指代 + 额外内容必须整体替换 ----------------


def test_pronoun_with_extra_content_is_replaced_and_deixis_stripped(rewriter) -> None:
    outcome = rewriter.rewrite("那它和睡眠呢？", _context("非勺型高血压"))
    assert outcome.applied is True
    assert outcome.standalone == "非勺型高血压和睡眠呢?"
    assert "它" not in outcome.standalone


def test_pronoun_word_not_split_by_shorter_token(rewriter) -> None:
    """「这个病」不能被「这个」抢先替换成「高血压病」。"""
    outcome = rewriter.rewrite("那这个病严重吗？", _context())
    assert outcome.standalone.startswith("高血压")


def test_other_does_not_count_as_pronoun(rewriter) -> None:
    """「其他」里的「他」不是指代（该句也没有省略标记）。"""
    outcome = rewriter.rewrite("高血压的其他并发症有哪些？", _context())
    assert outcome.applied is False


# ---------------- R1：疑问词不是省略标记 ----------------


def test_wh_words_are_not_ellipsis_markers() -> None:
    for word in ("怎么", "为什么", "如何"):
        assert word not in ELLIPSIS_MARKERS


@pytest.mark.parametrize("question", ["感冒怎么治疗", "为什么会嗓子疼", "如何预防流感"])
def test_independent_wh_question_is_not_prefixed(rewriter, question: str) -> None:
    outcome = rewriter.rewrite(question, _context())
    assert outcome.applied is False, f"{question} 不应被上一轮主体污染"
    assert outcome.standalone == question


def test_greeting_is_not_rewritten(rewriter) -> None:
    outcome = rewriter.rewrite("你好", _context())
    assert outcome.applied is False


# ---------------- 规则 0 / R4b：无历史、已知新实体 ----------------


def test_no_history_never_rewrites(rewriter) -> None:
    context = ConversationContext(subject=HealthEntity("高血压", DISEASE))
    outcome = rewriter.rewrite("那它呢？", context)
    assert outcome.applied is False


def test_no_subject_never_rewrites(rewriter) -> None:
    context = ConversationContext(turns=(ConversationTurn(question="你好"),))
    outcome = rewriter.rewrite("那它呢？", context)
    assert outcome.applied is False


def test_known_new_entity_with_extra_content_is_not_rewritten(rewriter) -> None:
    """R4b：「换成糖尿病」不是指代，不能拼成「高血压 换成糖尿病」。"""
    hints = (HealthEntity("糖尿病", DISEASE),)
    outcome = rewriter.rewrite("换成糖尿病", _context(), hints)
    assert outcome.applied is False
    assert outcome.new_subject is True


# ---------------- v3.1：自足问句不得被补主体 / 不得误判新主体 ----------------


def test_self_contained_question_with_subject_is_not_prefixed(rewriter) -> None:
    """「那高血压患者能吃海鲜吗」已含主体，不能再拼一个「高血压」（去重保护）。"""
    outcome = rewriter.rewrite("那高血压患者能吃海鲜吗？", _context())
    assert outcome.applied is False
    assert outcome.standalone == "那高血压患者能吃海鲜吗?"


def test_full_clause_with_ne_is_not_bare_new_subject(rewriter) -> None:
    """「高血压是什么病呢」是完整问句，不是「那X呢」，不能标成新主体（防误继承）。"""
    outcome = rewriter.rewrite("高血压是什么病呢？", _context())
    assert outcome.applied is False
    assert outcome.bare_new_subject is False
    assert outcome.new_subject is False


def test_self_contained_question_with_ne_is_not_prefixed(rewriter) -> None:
    """「高血压吃什么好呢」结尾的「呢」不是省略标记，不得前缀主体。"""
    outcome = rewriter.rewrite("高血压吃什么好呢？", _context())
    assert outcome.applied is False
    assert outcome.bare_new_subject is False


def test_prefix_marker_strips_leading_deixis(rewriter) -> None:
    """「那怎么办」应补成「高血压 怎么办」，而不是「高血压 那怎么办」。"""
    outcome = rewriter.rewrite("那怎么办？", _context())
    assert outcome.applied is True
    assert outcome.standalone == "高血压 怎么办?"


# ---------------- R6：失败回退（B1 / A6） ----------------


def test_overlong_candidate_falls_back_to_original(rewriter) -> None:
    """长主体 + 代词替换会超过 200 字上限，必须回退原问题而不是抛异常。"""
    long_name = "长" * 100  # HealthEntity 上限 100 字
    question = "那它和" + "睡" * 120 + "呢？"  # 替换后 > 200 字上限
    outcome = rewriter.rewrite(question, _context(long_name))
    assert outcome.applied is False
    assert outcome.question.text.startswith("那它和")


def test_candidate_equal_to_original_is_not_applied(rewriter) -> None:
    """「咽喉」类同义改写退化时不得空转标记 applied。"""
    outcome = rewriter.rewrite("高血压", _context("高血压"))
    assert outcome.applied is False


def test_rewrite_does_not_touch_original_question(rewriter) -> None:
    from contexts.medical_qa.domain.value_objects import Question

    original = Question.of("那它呢？")
    before = original.text
    rewriter.rewrite(original.normalized, _context())
    assert original.text == before

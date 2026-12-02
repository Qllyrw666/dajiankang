"""S7 批次 7.1 单测：评估用例集的结构与覆盖。

锁定：
- 用例集恰好 36 条（18 类固定意图 × 2），id 唯一且连续；
- 每条用例字段合法、ACC 引用格式正确、关键词非空；
- 用例标注的意图必须能被**规则识别器**复现（防止标注与实现悄悄脱节）；
- 结构异常（重复 id / 未知意图 / 缺关键词 / 数量不符）必须报错，不得静默跳过。
"""

from __future__ import annotations

import copy
import re

import pytest

from contexts.medical_qa.domain.rules import DEFAULT_INTENT_RULES
from contexts.medical_qa.domain.services import RuleBasedIntentRecognizer
from contexts.medical_qa.domain.value_objects import Question
from eval.evaluator import load_cases, validate_cases

pytestmark = pytest.mark.unit

_ACC_PATTERN = re.compile(r"^ACC-0(0[1-9]|[12][0-9]|3[0-5])$")


def test_case_file_has_exactly_36_unique_ids() -> None:
    cases = load_cases()
    ids = [case["id"] for case in cases]
    assert len(cases) == 36
    assert len(set(ids)) == 36
    assert ids == [f"C{index:02d}" for index in range(1, 37)]


def test_each_fixed_intent_has_two_cases() -> None:
    cases = load_cases()
    fixed = {rule.query_type.value for rule in DEFAULT_INTENT_RULES}
    counts: dict[str, int] = {}
    for case in cases:
        key = case["expected"]["intent"]
        counts[key] = counts.get(key, 0) + 1
    assert set(counts) == fixed
    assert all(count == 2 for count in counts.values())


def test_every_case_has_valid_acc_references() -> None:
    for case in load_cases():
        refs = case.get("acc") or []
        assert refs, f"{case['id']} 未关联 ACC"
        assert all(_ACC_PATTERN.match(ref) for ref in refs), f"{case['id']} ACC 引用格式错误: {refs}"


def test_expected_fields_are_complete() -> None:
    for case in load_cases():
        expected = case["expected"]
        assert expected["status"] == "ok"
        assert expected["sources"] == ["knowledge_graph"]
        assert expected["must_contain"], f"{case['id']} 缺少关键内容断言"
        assert case.get("note"), f"{case['id']} 缺少用例说明"


def test_annotated_intent_is_reproducible_by_rule_recognizer() -> None:
    recognizer = RuleBasedIntentRecognizer()
    mismatched: list[str] = []
    for case in load_cases():
        intent = recognizer.recognize(Question.of(case["question"]))
        if intent.query_type.value != case["expected"]["intent"]:
            mismatched.append(
                f"{case['id']} 标注 {case['expected']['intent']} 实际 {intent.query_type.value}"
            )
    assert not mismatched, "用例标注与规则识别不一致:\n" + "\n".join(mismatched)


def test_validate_rejects_duplicate_id() -> None:
    cases = load_cases()
    broken = copy.deepcopy(cases)
    broken[1]["id"] = broken[0]["id"]
    with pytest.raises(ValueError, match="重复"):
        validate_cases(broken)


def test_validate_rejects_unknown_intent() -> None:
    cases = load_cases()
    broken = copy.deepcopy(cases)
    broken[0]["expected"]["intent"] = "not_a_query_type"
    with pytest.raises(ValueError, match="expected.intent 非法"):
        validate_cases(broken)


def test_validate_rejects_missing_must_contain() -> None:
    cases = load_cases()
    broken = copy.deepcopy(cases)
    broken[0]["expected"]["must_contain"] = []
    with pytest.raises(ValueError, match="must_contain"):
        validate_cases(broken)


def test_validate_rejects_wrong_case_count() -> None:
    cases = load_cases()
    with pytest.raises(ValueError, match="不足 2 条|用例总数"):
        validate_cases(cases[:-1])

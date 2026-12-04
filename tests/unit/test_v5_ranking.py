"""v5 单测：疾病候选排序（第四轮评审的"口径断裂"修复）。

核心断言：
- 常见病先验必须在**预筛**阶段介入，否则字典序会先把"感冒"挤掉；
- 条目完整度只是区分项，不能让"症状条目极多的罕见病"盖过常见病；
- 同输入两次排序结果完全一致（验收可复算）。
"""

from __future__ import annotations

import pytest

from contexts.medical_qa.domain.ranking import (
    COMMON_DISEASE_PRIOR,
    Candidate,
    preselect,
    rank_candidates,
)

pytestmark = pytest.mark.unit


def test_preselect_includes_prior_even_if_lexicographically_late():
    """150 个字典序在前的疾病 + 感冒：感冒必须靠先验进入预筛集合。"""
    candidates = [Candidate(f"阿{i:03d}病", 1) for i in range(300)]
    candidates.append(Candidate("感冒", 1))
    selected = [c.disease for c in preselect(candidates, limit=150)]
    assert "感冒" in selected


def test_preselect_prefers_more_hit_symptoms():
    candidates = [Candidate("感冒", 1), Candidate("肺炎", 2), Candidate("胃炎", 1)]
    selected = preselect(candidates, limit=2)
    assert [c.disease for c in selected][0] == "肺炎"


def test_prior_common_cold_wins_top1():
    candidates = [Candidate("感冒", 1), Candidate("阿米巴病", 1), Candidate("肺炎", 1)]
    top = rank_candidates(candidates, coverage={"感冒": 12, "肺炎": 8}, top_n=3)
    assert top[0] == "感冒"


def test_weak_high_coverage_disease_does_not_beat_prior():
    """非先验、仅 1 个症状命中、条目 999 的疾病不得盖过常见病。"""
    candidates = [Candidate("感冒", 1), Candidate("罕见病X", 1)]
    top = rank_candidates(candidates, coverage={"罕见病X": 999, "感冒": 5}, top_n=2)
    assert top[0] == "感冒"


def test_ranking_is_deterministic():
    candidates = [Candidate("乙病", 1), Candidate("甲病", 1), Candidate("丙病", 1)]
    first = rank_candidates(candidates, top_n=3)
    second = rank_candidates(list(reversed(candidates)), top_n=3)
    assert first == second


def test_candidate_clamps_hit_to_at_least_one():
    assert Candidate("感冒", 0).hit == 1


def test_prior_set_contains_common_cold():
    assert "感冒" in COMMON_DISEASE_PRIOR

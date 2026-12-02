"""S5 单测：``EvidenceCoverageReliabilityChecker``（FR-023 / 12.5）。

验收：有据 / 部分有据 / 无据 / 空证据 / 检查过程异常返回 UNKNOWN；
不得声称已确认、不暴露内部信息。零外部依赖。
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from contexts.medical_qa.domain.enums import ReliabilityLevel, SourceType
from contexts.medical_qa.domain.value_objects import Evidence, EvidenceBundle
from contexts.medical_qa.infrastructure.reliability_checker import (
    SUPPORTED_THRESHOLD,
    EvidenceCoverageReliabilityChecker,
)

pytestmark = pytest.mark.unit


def _bundle(*contents: str) -> EvidenceBundle:
    b = EvidenceBundle()
    for c in contents:
        b.add(Evidence(c, SourceType.KNOWLEDGE_GRAPH, "知识图谱/Disease"))
    return b


def test_empty_evidence_is_unsupported():
    assert EvidenceCoverageReliabilityChecker().check("任意回答", EvidenceBundle()) is ReliabilityLevel.UNSUPPORTED


def test_answer_fully_grounded_in_evidence_is_supported():
    ev = _bundle("难产的常见症状包括宫缩乏力与产程延长")
    text = "难产的常见症状包括宫缩乏力与产程延长。"
    assert EvidenceCoverageReliabilityChecker().check(text, ev) is ReliabilityLevel.SUPPORTED


def test_partially_grounded_answer_is_partially_supported():
    ev = _bundle("难产的常见症状包括宫缩乏力")
    text = "难产的常见症状包括宫缩乏力。此外该病一定能彻底根治。"
    assert EvidenceCoverageReliabilityChecker().check(text, ev) is ReliabilityLevel.PARTIALLY_SUPPORTED


def test_unrelated_answer_is_unsupported():
    ev = _bundle("难产的常见症状包括宫缩乏力")
    text = "建议每天进行有氧运动并保持心情愉快。"
    assert EvidenceCoverageReliabilityChecker().check(text, ev) is ReliabilityLevel.UNSUPPORTED


def test_checker_exception_returns_unknown_and_never_raises():
    """12.5：检查过程异常不得阻断问答，也不得声称已确认。"""
    class BrokenBundle:
        @property
        def items(self):
            raise RuntimeError("checker exploded")

    checker = EvidenceCoverageReliabilityChecker()
    # 故意传入结构不完整的替身，验证检查器异常时降级为 UNKNOWN
    assert checker.check("回答", BrokenBundle()) is ReliabilityLevel.UNKNOWN  # type: ignore[arg-type]


def test_threshold_is_configurable():
    strict = EvidenceCoverageReliabilityChecker(threshold=0.99)
    lenient = EvidenceCoverageReliabilityChecker(threshold=0.01)
    # 覆盖率约 0.6：宽松阈值判有据、严格阈值判无据
    ev = _bundle("难产的常见症状包括宫缩乏力与产程延长")
    text = "难产的常见症状包括宫缩乏力，还需要注意休息。"
    assert lenient.check(text, ev) is ReliabilityLevel.SUPPORTED
    assert strict.check(text, ev) is ReliabilityLevel.UNSUPPORTED
    assert strict.threshold == 0.99
    assert SUPPORTED_THRESHOLD == 0.30


def test_short_answer_uses_full_text_coverage():
    ev = _bundle("可以")
    assert EvidenceCoverageReliabilityChecker().check("可以", ev) is ReliabilityLevel.SUPPORTED

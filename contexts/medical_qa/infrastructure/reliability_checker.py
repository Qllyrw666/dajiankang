"""S5：``ReliabilityCheckerPort`` 实现（FR-023 / 12.5 / ACC-018~021）。

判定思路（纯本地、零外部依赖、可解释）：
- 把回答切成短句，逐句计算与证据集合的**字符二元组覆盖率**；
- 覆盖率 >= 高阈值 → 该句有直接依据；否则视为缺乏直接依据；
- 全部有据 → ``SUPPORTED``；部分有据 → ``PARTIALLY_SUPPORTED``；
- 证据为空 / 全部无据 → ``UNSUPPORTED``；
- **12.5：检查过程本身异常时返回 ``UNKNOWN``**，绝不声称「已确认」，也不阻断问答。

不向用户暴露阈值、分数、模块名等内部信息；本模块只返回领域枚举。
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from config.logging_config import get_logger

from contexts.medical_qa.domain.enums import ReliabilityLevel
from contexts.medical_qa.domain.value_objects import EvidenceBundle

logger = get_logger(__name__)

__all__ = ["EvidenceCoverageReliabilityChecker", "SUPPORTED_THRESHOLD", "MIN_SENTENCE_LENGTH"]

SUPPORTED_THRESHOLD = 0.30
MIN_SENTENCE_LENGTH = 4

_SENTENCE_SPLIT = re.compile(r"[。！？!?；;\n]+")
_NON_WORD = re.compile(r"[\s，,、：:（）()\"'`《》<>·…—\-]+")


def _clean(text: str) -> str:
    return _NON_WORD.sub("", text or "")


def _bigrams(text: str) -> set[str]:
    cleaned = _clean(text)
    if len(cleaned) < 2:
        return {cleaned} if cleaned else set()
    return {cleaned[i:i + 2] for i in range(len(cleaned) - 1)}


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_SPLIT.split(text or "") if len(_clean(s)) >= MIN_SENTENCE_LENGTH]


def _coverage(sentence: str, evidence_grams: set[str]) -> float:
    grams = _bigrams(sentence)
    if not grams or not evidence_grams:
        return 0.0
    return len(grams & evidence_grams) / len(grams)


class EvidenceCoverageReliabilityChecker:
    """基于证据覆盖率的可靠性检查器；构造无副作用。"""

    def __init__(self, threshold: float = SUPPORTED_THRESHOLD) -> None:
        self._threshold = max(0.0, min(1.0, float(threshold)))

    @property
    def threshold(self) -> float:
        return self._threshold

    def check(self, answer_text: str, evidence: EvidenceBundle) -> ReliabilityLevel:
        """返回可靠性等级；任何异常都降级为 ``UNKNOWN``（12.5）。"""
        try:
            return self._check(answer_text, evidence)
        except Exception as exc:
            # 只记类型，不记回答内容 / 证据内容
            logger.warning("回答依据检查失败，按 UNKNOWN 处理: %s", type(exc).__name__)
            return ReliabilityLevel.UNKNOWN

    def _check(self, answer_text: str, evidence: EvidenceBundle) -> ReliabilityLevel:
        items: Iterable = getattr(evidence, "items", ()) or ()
        contents = [str(getattr(e, "content", "") or "") for e in items]
        contents = [c for c in contents if c.strip()]
        if not contents:
            return ReliabilityLevel.UNSUPPORTED

        evidence_grams: set[str] = set()
        for content in contents:
            evidence_grams |= _bigrams(content)

        sentences = _sentences(answer_text)
        if not sentences:
            # 极短回答：直接用全文覆盖率判断
            return (
                ReliabilityLevel.SUPPORTED
                if _coverage(answer_text or "", evidence_grams) >= self._threshold
                else ReliabilityLevel.UNSUPPORTED
            )

        supported = sum(
            1 for s in sentences if _coverage(s, evidence_grams) >= self._threshold
        )
        if supported == len(sentences):
            return ReliabilityLevel.SUPPORTED
        if supported > 0:
            return ReliabilityLevel.PARTIALLY_SUPPORTED
        return ReliabilityLevel.UNSUPPORTED

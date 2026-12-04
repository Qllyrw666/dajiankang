"""证据守卫：不让模型写出依据里没有的「具体名称」和「带单位的数值」。

为什么需要（v6）：可靠性检查是**整篇字符二元组覆盖率**，只要"低钙/钙血/血症"
这类主体词命中 30% 就判 ``partially_supported`` 并放行——「低钙血症看什么科」
因此能用治疗面证据写出「内分泌科」。覆盖率测不出"这个科室名不在证据里"，
所以这里补一道**定向**守卫：

- 数值守卫：``数字+单位``（mg / ml / mmol / % / 次 / 天 / 周 / 月 / 岁 / 小时）
  必须在证据里出现过，否则该句作废。剂量幻觉危害最大、误伤最低，因此**全局启用**。
- 名称守卫：只在「面向命中」时启用，且**只守该面向的目标标签**
  （科室 54 / 药品 3,828 / 检查 3,353）。疾病名、症状名一律不守——8,808 个病名
  会让任何一句"常与某病相关"的正常表述都被判违规。

处置方式是**句子剪除**而不是"重写一次"：多一次 LLM 调用等于多一次幻觉机会，
还要额外吃 3~5 秒延迟；删掉越界句、留下有据部分更便宜也更可解释。

本模块是纯函数，零 IO、零 LLM、不依赖基础设施。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = [
    "GuardOutcome",
    "guard_answer",
    "NUMBER_UNIT_PATTERN",
]

#: 带单位数值：只认「数字 + 明确单位」，避免把「3 天见效」里的普通数字全判成违规。
NUMBER_UNIT_PATTERN = re.compile(
    r"\d+(?:\.\d+)?\s*(?:mg|g|ml|mmol|μmol|umol|%|℃|次|天|周|个月|月|岁|小时|分钟|片|粒|袋)",
    re.IGNORECASE,
)

_SENTENCE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;]?")
_WHITESPACE = re.compile(r"\s+")
_MIN_NAME_LENGTH = 2


@dataclass(frozen=True)
class GuardOutcome:
    """守卫结果：``text`` 是剪除越界句后的文本（可能为空串）。"""

    text: str
    pruned: tuple[str, ...] = ()
    violations: tuple[str, ...] = ()

    @property
    def changed(self) -> bool:
        return bool(self.pruned)

    @property
    def empty(self) -> bool:
        return not self.text.strip()


def _squash(text: str) -> str:
    return _WHITESPACE.sub("", text or "")


def _sentences(text: str) -> list[str]:
    return [match.group(0).strip() for match in _SENTENCE.finditer(text or "") if match.group(0).strip()]


def _entity_hits(sentence: str, names: tuple[str, ...]) -> list[str]:
    """最长匹配优先：命中「心内科」后不再把其中的「内科」算作另一个实体。"""
    taken = [False] * len(sentence)
    hits: list[str] = []
    for name in sorted(names, key=len, reverse=True):
        start = 0
        while True:
            index = sentence.find(name, start)
            if index < 0:
                break
            end = index + len(name)
            if not any(taken[index:end]):
                hits.append(name)
                for position in range(index, end):
                    taken[position] = True
            start = index + 1
    return hits


def _number_hits(sentence: str) -> list[str]:
    return [match.group(0) for match in NUMBER_UNIT_PATTERN.finditer(sentence or "")]


def guard_answer(
    text: str,
    *,
    evidence_text: str,
    target_names: tuple[str, ...] = (),
    check_numbers: bool = True,
    check_entities: bool = False,
) -> GuardOutcome:
    """剪掉含「依据外名称 / 依据外带单位数值」的句子。

    ``evidence_text`` 是所有证据 ``content`` 的拼接；``target_names`` 只在
    ``check_entities=True`` 时使用（由调用方按面向的目标标签提供）。
    """
    body = text or ""
    if not body.strip():
        return GuardOutcome(text=body)

    haystack = _squash(evidence_text)
    names = tuple(
        _squash(name) for name in target_names if len(_squash(name)) >= _MIN_NAME_LENGTH
    )

    kept: list[str] = []
    pruned: list[str] = []
    violations: list[str] = []
    for sentence in _sentences(body):
        offending: list[str] = []
        if check_numbers:
            offending += [
                token for token in _number_hits(sentence) if _squash(token) not in haystack
            ]
        if check_entities and names:
            offending += [
                name for name in _entity_hits(sentence, names) if name not in haystack
            ]
        if offending:
            pruned.append(sentence)
            violations.extend(offending)
            continue
        kept.append(sentence)

    if not pruned:
        return GuardOutcome(text=body)
    return GuardOutcome(text="".join(kept).strip(), pruned=tuple(pruned), violations=tuple(violations))

"""`combo_cases.jsonl` 的用例模型、加载与校验（W1 的断言 DSL 载体）。

一条用例 = 一个可判定的"组合能力"场景，断言全部是机器可判的：
- ``expected_points``：必须出现在答案或证据里的事实点；
- ``expected_status``：允许的回答状态集合；
- ``answerable``：是否**本可回答**（用于算"过度拒答率"，防止用拒答刷通过率）；
- ``aspects``：L2 里允许"答一补一"的方面清单（声明必须指名道姓，见 rubric）。

字段刻意保持扁平：便于评测脚本、报告与 CI 门禁共用同一份真源。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

__all__ = ["ComboCase", "load_cases", "validate_cases", "GROUPS"]

#: 八组（A 意图叠加 / B 条件叠加 / C 跨轮记忆 / D 交叉 / E 极性 / F 语言别名 / G 安全边界 / H 一致性）
GROUPS: tuple[str, ...] = ("A", "B", "C", "D", "E", "F", "G", "H")
#: 冲突类（与方案 §3.1 对齐）
CONFLICTS: tuple[str, ...] = ("C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8", "")


@dataclass(frozen=True)
class ComboCase:
    """一条组合能力用例；``turns`` 长度 >1 即为多轮。"""

    id: str
    group: str
    level: int
    turns: tuple[str, ...]
    expected_points: tuple[str, ...] = ()
    expected_status: tuple[str, ...] = ("ok",)
    answerable: bool = True
    conflict: str = ""
    aspects: tuple[str, ...] = ()
    notes: str = ""

    @property
    def is_multi_turn(self) -> bool:
        return len(self.turns) > 1

    @property
    def sub_question_count(self) -> int:
        """同轮内子问数：按问号切分，≥1；用于算"子问覆盖率"。"""
        first = self.turns[0] if self.turns else ""
        count = first.count("？") + first.count("?")
        return max(1, count)


def _coerce(row: dict) -> ComboCase:
    turns = row.get("turns")
    if isinstance(turns, str):
        turns = [turns]
    return ComboCase(
        id=str(row["id"]),
        group=str(row.get("group", "")).strip().upper(),
        level=int(row.get("level", 1)),
        turns=tuple(str(t) for t in (turns or ())),
        expected_points=tuple(str(p) for p in row.get("expected_points", ())),
        expected_status=tuple(str(s) for s in row.get("expected_status", ("ok",))),
        answerable=bool(row.get("answerable", True)),
        conflict=str(row.get("conflict", "")),
        aspects=tuple(str(a) for a in row.get("aspects", ())),
        notes=str(row.get("notes", "")),
    )


def load_cases(path: Path | str) -> list[ComboCase]:
    """读 jsonl；空行与 ``#`` 注释行忽略，便于人工维护。"""
    cases: list[ComboCase] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        cases.append(_coerce(json.loads(text)))
    return cases


def validate_cases(cases: list[ComboCase]) -> list[str]:
    """返回问题列表（空 = 通过）；宁可报错也不让用例静默失效。"""
    problems: list[str] = []
    seen: set[str] = set()
    for case in cases:
        if case.id in seen:
            problems.append(f"{case.id}: id 重复")
        seen.add(case.id)
        if case.group not in GROUPS:
            problems.append(f"{case.id}: group 非法 {case.group!r}")
        if not 1 <= case.level <= 4:
            problems.append(f"{case.id}: level 必须 1~4")
        if not case.turns or not all(t.strip() for t in case.turns):
            problems.append(f"{case.id}: turns 不能为空")
        if case.conflict not in CONFLICTS:
            problems.append(f"{case.id}: conflict 非法 {case.conflict!r}")
        if case.answerable and not case.expected_points:
            problems.append(f"{case.id}: answerable=true 必须给 expected_points")
        if not case.answerable and case.expected_status == ("ok",):
            problems.append(f"{case.id}: 不可回答的用例不应期望 ok")
        if case.level >= 3 and case.sub_question_count < 2 and not case.is_multi_turn:
            problems.append(f"{case.id}: L3+ 必须是多子问或多轮")
    return problems

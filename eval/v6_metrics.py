"""v6 指标：把「依据是否真的支撑了回答」变成可测量的四个比率。

为什么单独放 eval 而不进应用层：这些是**离线评估**口径，线上只需日志字段
（``qa_aspect`` / ``qa_guard``）。应用层保持只做决策、不做统计。

四个指标（与 P5 验收表一致）：
- ``numeric_violation_rate``：回答里出现依据外的「数字+单位」的比例——**硬指标 0**；
- ``unsupported_entity_rate``：定向面向里出现依据外名称（科室/药/检查）的比例，目标 <1%；
- ``grounded_rate``：至少有一条证据支撑的回答比例（越高越好，但靠检索提升而不是靠放松约束）；
- ``refusal_rate``：明确说"未收录"的比例——**只观察，不设阈值**，
  设了上限的"诚实指标"一定会被优化掉。

用法：
    from eval.v6_metrics import measure
    report = measure(records, names_for=lambda label: resolver.known_names(label))
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from contexts.medical_qa.application.aspect import (
    aspect_of_flags,
    aspect_target_label,
)
from contexts.medical_qa.application.guards import guard_answer

__all__ = ["measure", "REFUSAL_MARKER"]

#: 拒绝话术的稳定标记（``application.aspect.missing_aspect_text`` 的固定前缀）
REFUSAL_MARKER = "未收录"


def _rate(hits: int, total: int) -> float:
    return round(hits / total, 4) if total else 0.0


def measure(
    records: Iterable[Mapping[str, Any]],
    *,
    names_for: Callable[[str], Iterable[str]] | None = None,
) -> dict[str, float]:
    """按记录统计四个比率。

    每条记录需含：``answer``（回答文本）、``evidence``（证据文本拼接）、
    可选 ``aspect``（信息面）与 ``flags``（内部标记，用于推导 aspect）。
    """
    total = numeric_bad = entity_bad = grounded = refused = 0
    for record in records:
        answer = str(record.get("answer") or "")
        evidence_text = str(record.get("evidence") or "")
        total += 1
        if evidence_text.strip():
            grounded += 1
        if REFUSAL_MARKER in answer:
            refused += 1
        aspect = str(record.get("aspect") or aspect_of_flags(record.get("flags") or ()))
        names: tuple[str, ...] = ()
        if aspect and callable(names_for):
            label = aspect_target_label(aspect)
            if label:
                names = tuple(names_for(label) or ())
        outcome = guard_answer(
            answer,
            evidence_text=evidence_text,
            target_names=names,
            check_numbers=True,
            check_entities=bool(names),
        )
        if not outcome.violations:
            continue
        if any(token[0].isdigit() for token in outcome.violations):
            numeric_bad += 1
        else:
            entity_bad += 1

    return {
        "total": float(total),
        "numeric_violation_rate": _rate(numeric_bad, total),
        "unsupported_entity_rate": _rate(entity_bad, total),
        "grounded_rate": _rate(grounded, total),
        "refusal_rate": _rate(refused, total),
    }

"""P5 单测：v6 四个指标的统计口径（干跑，不剪句）。"""

from __future__ import annotations

import pytest

from eval.v6_metrics import measure

pytestmark = pytest.mark.unit

_NAMES = {"Department": ("内科", "血液科", "内分泌科")}


def _names_for(label: str) -> tuple[str, ...]:
    return _NAMES.get(label, ())


def test_measure_counts_grounded_refusal_and_violations():
    records = [
        # 有据、无越界
        {
            "answer": "低钙血症建议挂号：内科、血液科。",
            "evidence": "低钙血症 建议挂号 内科 低钙血症 就诊科室 血液科",
            "aspect": "department",
        },
        # 有据，但引入了依据外的科室名
        {
            "answer": "低钙血症建议挂号：内科。也可以看内分泌科。",
            "evidence": "低钙血症 建议挂号 内科",
            "aspect": "department",
        },
        # 有据，但编了剂量
        {
            "answer": "低钙血症建议挂号：内科。每日补钙 1200 mg。",
            "evidence": "低钙血症 建议挂号 内科",
            "aspect": "department",
        },
        # 无据拒答
        {
            "answer": "现有资料未收录「感冒」的生产厂商信息。",
            "evidence": "",
            "flags": ["aspect:manufacturer"],
        },
    ]
    report = measure(records, names_for=_names_for)
    assert report["total"] == 4.0
    assert report["grounded_rate"] == 0.75
    assert report["refusal_rate"] == 0.25
    assert report["unsupported_entity_rate"] == 0.25
    assert report["numeric_violation_rate"] == 0.25


def test_measure_empty_input_is_zero_not_error():
    report = measure([], names_for=_names_for)
    assert report["total"] == 0.0
    assert report["grounded_rate"] == 0.0


def test_measure_without_names_only_checks_numbers():
    records = [
        {
            "answer": "低钙血症建议挂号：内分泌科。",
            "evidence": "低钙血症 建议挂号 内科",
            "aspect": "department",
        }
    ]
    report = measure(records)  # 不提供名称白名单 → 名称守卫关闭
    assert report["unsupported_entity_rate"] == 0.0

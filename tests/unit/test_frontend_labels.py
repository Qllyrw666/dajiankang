"""前端标签表的契约测试。

前端为了在后端不可达时仍能展示，保留了一份 ``labels.json`` 兜底表。
本测试把它与后端枚举逐项比对，防止出现「两边各写一遍、慢慢漂移」——
上一版前端就因为只映射了 ``partial``、来源写成 ``documents``，真实联调时
可靠度与来源全部显示异常。

只读文件，不启动服务、不依赖 Node。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from contexts.medical_qa.domain.enums import (
    QUERY_TYPE_LABELS,
    RELIABILITY_LABELS,
    SOURCE_TYPE_LABELS,
    QueryType,
    ReliabilityLevel,
    SourceType,
)

pytestmark = pytest.mark.unit

_LABELS_PATH = (
    Path(__file__).resolve().parents[2] / "frontend" / "src" / "api" / "labels.json"
)


@pytest.fixture(scope="module")
def labels() -> dict:
    assert _LABELS_PATH.exists(), f"缺少前端标签兜底表：{_LABELS_PATH}"
    return json.loads(_LABELS_PATH.read_text(encoding="utf-8"))


def test_query_type_labels_match_backend(labels):
    table = labels["query_types"]
    assert set(table) == {item.value for item in QueryType}
    for item in QueryType:
        assert table[item.value] == QUERY_TYPE_LABELS[item], item
    assert len(table) == 22


def test_source_labels_match_backend(labels):
    table = labels["sources"]
    assert set(table) == {item.value for item in SourceType}
    for item in SourceType:
        assert table[item.value] == SOURCE_TYPE_LABELS[item], item


def test_reliability_labels_match_backend(labels):
    table = labels["reliability_levels"]
    assert set(table) == {item.value for item in ReliabilityLevel}
    for item in ReliabilityLevel:
        assert table[item.value] == RELIABILITY_LABELS[item], item
    # unknown 必须表达「未校验」，不能写成「无依据」
    assert table[ReliabilityLevel.UNKNOWN.value] == "未校验"
    assert table[ReliabilityLevel.PARTIALLY_SUPPORTED.value] == "部分依据"

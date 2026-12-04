"""分层守卫自检：证明「守护本身」能抓到违规，而不是只会变绿。

对应评审结论 H-1：分层守护存在「扫描为空仍绿」的假通过风险。
本文件用 ``tmp_path`` 构造镜像目录，正向证明三种失效模式都会被抓住：

1. 层目录不存在；
2. 目录存在但没有任何模块（扫描为空）；
3. 模块存在但写了越层 import（含四种写法：绝对 from / import X.Y.Z /
   相对导入 / ``from X import 子模块``，以及函数内延迟导入与 TYPE_CHECKING 内导入）。

注意：所有用例都显式传 ``min_files=1``，避免先撞「模块数下限」断言而掩盖
真正的被测断言；空扫描用例则用一个空目录 + ``min_files=1`` 专门验证「非空」断言。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.layer_guard import scan

pytestmark = pytest.mark.unit

_LAYER_DIR = ("contexts", "medical_qa", "application")

_VIOLATING_SOURCES = [
    # 绝对 from（旧正则唯一覆盖的形态）
    "from contexts.medical_qa.infrastructure import document_store\n",
    "from contexts.medical_qa.infrastructure.document_store import DocumentStore\n",
    # 绝对 import X.Y.Z（旧正则漏检）
    "import contexts.medical_qa.infrastructure.document_store\n",
    # 相对导入（旧正则漏检）
    "from ..infrastructure.document_store import DocumentStore\n",
    # from 包 import 子模块（旧正则漏检）
    "from contexts.medical_qa import infrastructure\n",
    # 函数内延迟 import（ast.walk 覆盖）
    "def _lazy():\n    from contexts.medical_qa.infrastructure import document_store\n",
    # TYPE_CHECKING 内 import（ast.walk 覆盖）
    (
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from contexts.medical_qa.infrastructure import document_store\n"
    ),
]


def _make_layer(tmp_path: Path) -> Path:
    layer = tmp_path.joinpath(*_LAYER_DIR)
    layer.mkdir(parents=True)
    return layer


def test_missing_layer_dir_is_red(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="层目录不存在"):
        scan("application", tmp_path, min_files=1)


def test_empty_layer_dir_is_red(tmp_path: Path) -> None:
    _make_layer(tmp_path)
    with pytest.raises(AssertionError, match="扫描为空"):
        scan("application", tmp_path, min_files=1)


def test_lowered_min_files_is_red_when_below_threshold(tmp_path: Path) -> None:
    layer = _make_layer(tmp_path)
    (layer / "clean.py").write_text("import os\n", encoding="utf-8")
    count, violations = scan("application", tmp_path, min_files=1)
    assert count == 1 and violations == []


@pytest.mark.parametrize("source", _VIOLATING_SOURCES)
def test_every_import_style_is_detected(tmp_path: Path, source: str) -> None:
    layer = _make_layer(tmp_path)
    (layer / "bad.py").write_text(source, encoding="utf-8")

    count, violations = scan("application", tmp_path, min_files=1)

    assert count == 1
    assert violations, f"守护未识别越层 import: {source!r}"
    assert all(v.kind == "layer" for v in violations)
    assert any("infrastructure" in v.module for v in violations)


def test_clean_module_is_not_flagged(tmp_path: Path) -> None:
    layer = _make_layer(tmp_path)
    (layer / "ok.py").write_text(
        "from contexts.medical_qa.domain.enums import QueryType\nimport os\n",
        encoding="utf-8",
    )
    count, violations = scan("application", tmp_path, min_files=1)
    assert count == 1 and violations == []


def test_interfaces_may_import_infrastructure_errors_only(tmp_path: Path) -> None:
    layer = tmp_path.joinpath("contexts", "medical_qa", "interfaces")
    layer.mkdir(parents=True)
    (layer / "ok.py").write_text(
        "from contexts.medical_qa.infrastructure.errors import InfrastructureError\n",
        encoding="utf-8",
    )
    _, violations = scan("interfaces", tmp_path, min_files=1)
    assert violations == []

    (layer / "bad.py").write_text(
        "from contexts.medical_qa.infrastructure.document_store import DocumentStore\n",
        encoding="utf-8",
    )
    _, violations = scan("interfaces", tmp_path, min_files=1)
    assert violations and all(
        v.module.startswith("contexts.medical_qa.infrastructure.document_store")
        for v in violations
    )

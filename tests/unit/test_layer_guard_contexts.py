"""A0 分层守护多上下文自检：登记完整性（扩散禁令）+ ops_console 正/负向自检。

锁定：
- ``MIN_FILES`` 是 ``FLOORS["medical_qa"]`` 的**同一对象**（既有 4 个测试文件零改动）；
- **扩散禁令**：``contexts/`` 下出现的每个上下文目录都必须登记 ``FLOORS`` + ``RULES``，
  登记了但目录不存在也要红 —— 防止「新增上下文忘记登记」导致守护空转；
- ops_console 正向：domain / application / interfaces / infrastructure 均无违规；
- 负向自检（守护必须能红）：
  1. ``ops.application`` 出现 ``contexts.medical_qa.infrastructure`` → 红；
  2. ``ops.domain`` 模块数低于下限 → 红；
  3. 未登记的上下文 → ``AssertionError``；
- 跨上下文白名单：ops 只允许依赖 ``contexts.medical_qa.domain`` 与共享契约
  ``contexts.medical_qa.interfaces.schemas`` / ``.errors``。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from config.settings import PROJECT_ROOT
from tests.support.layer_guard import (
    ALLOWED,
    DEFAULT_CONTEXT,
    EXTERNAL,
    FLOORS,
    FORBIDDEN,
    MIN_FILES,
    RULES,
    contexts_in,
    scan,
    scan_context,
)

pytestmark = pytest.mark.unit


def _write(layer_dir: Path, name: str, source: str) -> None:
    layer_dir.mkdir(parents=True, exist_ok=True)
    (layer_dir / name).write_text(source, encoding="utf-8")


# ---------------- 兼容面 ----------------


def test_min_files_is_same_object_as_medical_qa_floors():
    assert MIN_FILES is FLOORS[DEFAULT_CONTEXT] == FLOORS["medical_qa"]


def test_legacy_rule_dicts_match_registered_medical_qa_rules():
    for layer, rules in RULES["medical_qa"].items():
        assert rules["forbidden"] == tuple(FORBIDDEN.get(layer, ()))
        assert rules["allowed"] == tuple(ALLOWED.get(layer, ()))
        assert rules["external"] == tuple(EXTERNAL.get(layer, ()))


def test_scan_resolves_medical_qa_for_project_root():
    """既有调用点 ``scan(layer, PROJECT_ROOT)`` 行为不变（零改动）。"""
    for layer in MIN_FILES:
        assert scan(layer, PROJECT_ROOT) == scan_context("medical_qa", layer, PROJECT_ROOT)


# ---------------- 扩散禁令 ----------------


def test_every_context_directory_is_registered():
    on_disk = set(contexts_in(PROJECT_ROOT))
    assert on_disk, "contexts/ 下没有任何上下文目录"
    unregistered = on_disk - set(FLOORS)
    assert not unregistered, f"未登记的上下文（守护会空转）: {sorted(unregistered)}"
    for name in on_disk:
        assert name in RULES, f"上下文 {name} 缺少依赖规则登记"


def test_every_registered_context_exists_on_disk():
    missing = [name for name in FLOORS if name not in set(contexts_in(PROJECT_ROOT))]
    assert not missing, f"已登记但目录不存在: {missing}"


def test_registered_layers_all_have_rules():
    for context, floors in FLOORS.items():
        for layer in floors:
            assert layer in RULES[context], f"{context}.{layer} 缺少规则"


# ---------------- ops_console 正向 ----------------


@pytest.mark.parametrize("layer", ["domain", "application", "interfaces", "infrastructure"])
def test_ops_console_layers_are_clean(layer: str):
    count, violations = scan_context("ops_console", layer, PROJECT_ROOT)
    assert count >= FLOORS["ops_console"][layer]
    assert not violations, "；".join(str(v) for v in violations)


def test_ops_console_floors_are_the_frozen_values():
    assert FLOORS["ops_console"] == {
        "domain": 4,
        "application": 6,
        "interfaces": 5,
        "infrastructure": 1,
    }


# ---------------- ops_console 负向自检（守护必须能红） ----------------


def test_ops_application_importing_medical_qa_infrastructure_is_red(tmp_path: Path):
    layer = tmp_path / "contexts" / "ops_console" / "application"
    _write(
        layer,
        "bad.py",
        "from contexts.medical_qa.infrastructure.document_store import DocumentStore\n",
    )
    count, violations = scan_context("ops_console", "application", tmp_path, min_files=1)
    assert count == 1
    assert violations and all(v.kind == "layer" for v in violations)
    assert any("contexts.medical_qa.infrastructure" in v.module for v in violations)


@pytest.mark.parametrize(
    "source",
    [
        "import contexts.medical_qa.infrastructure.milvus_client\n",
        "from contexts.medical_qa.infrastructure import embedding\n",
        "from ..infrastructure.sqlite_db import OpsDatabase\n",
        "from contexts.ops_console.infrastructure.sqlite_db import OpsDatabase\n",
        "import scripts.ingest\n",
    ],
)
def test_ops_application_forbidden_import_styles_are_red(tmp_path: Path, source: str):
    layer = tmp_path / "contexts" / "ops_console" / "application"
    _write(layer, "bad.py", source)
    _, violations = scan_context("ops_console", "application", tmp_path, min_files=1)
    assert violations, f"守护未识别越层 import: {source!r}"


def test_ops_domain_below_floor_is_red(tmp_path: Path):
    layer = tmp_path / "contexts" / "ops_console" / "domain"
    _write(layer, "only_one.py", "import os\n")
    with pytest.raises(AssertionError, match="低于下限"):
        scan_context("ops_console", "domain", tmp_path)


def test_ops_domain_missing_dir_is_red(tmp_path: Path):
    with pytest.raises(AssertionError, match="层目录不存在"):
        scan_context("ops_console", "domain", tmp_path)


def test_ops_domain_empty_dir_is_red(tmp_path: Path):
    layer = tmp_path / "contexts" / "ops_console" / "domain"
    layer.mkdir(parents=True)
    with pytest.raises(AssertionError, match="扫描为空"):
        scan_context("ops_console", "domain", tmp_path)


def test_unregistered_context_is_red(tmp_path: Path):
    layer = tmp_path / "contexts" / "brand_new" / "domain"
    _write(layer, "x.py", "import os\n")
    with pytest.raises(AssertionError, match="未登记的上下文"):
        scan_context("brand_new", "domain", tmp_path)
    # scan() 按 root 推断到未登记上下文时同样必须红
    with pytest.raises(AssertionError, match="未登记的上下文"):
        scan("domain", tmp_path)


def test_ops_infrastructure_importing_ops_application_is_red(tmp_path: Path):
    layer = tmp_path / "contexts" / "ops_console" / "infrastructure"
    _write(layer, "bad.py", "from contexts.ops_console.application.auth_service import x\n")
    _, violations = scan_context("ops_console", "infrastructure", tmp_path, min_files=1)
    assert violations and violations[0].kind == "layer"


# ---------------- 跨上下文白名单 ----------------


def test_ops_may_depend_on_medical_qa_domain(tmp_path: Path):
    layer = tmp_path / "contexts" / "ops_console" / "domain"
    _write(layer, "ok.py", "from contexts.medical_qa.domain.enums import QueryType\n")
    _, violations = scan_context("ops_console", "domain", tmp_path, min_files=1)
    assert violations == []


@pytest.mark.parametrize("layer_name", ["application", "interfaces"])
def test_ops_may_use_shared_contracts(tmp_path: Path, layer_name: str):
    layer = tmp_path / "contexts" / "ops_console" / layer_name
    _write(
        layer,
        "ok.py",
        "from contexts.medical_qa.interfaces.schemas import ErrorCode\n"
        "from contexts.medical_qa.interfaces.errors import ApiError\n",
    )
    _, violations = scan_context("ops_console", layer_name, tmp_path, min_files=1)
    assert violations == []


def test_ops_interfaces_may_import_fastapi(tmp_path: Path):
    layer = tmp_path / "contexts" / "ops_console" / "interfaces"
    _write(layer, "ok.py", "from fastapi import APIRouter\n")
    _, violations = scan_context("ops_console", "interfaces", tmp_path, min_files=1)
    assert violations == []


def test_ops_domain_may_not_import_fastapi_or_sqlite(tmp_path: Path):
    layer = tmp_path / "contexts" / "ops_console" / "domain"
    _write(layer, "bad.py", "import fastapi\nimport sqlite3\n")
    _, violations = scan_context("ops_console", "domain", tmp_path, min_files=1)
    assert {v.module for v in violations} == {"fastapi", "sqlite3"}
    assert all(v.kind == "external" for v in violations)

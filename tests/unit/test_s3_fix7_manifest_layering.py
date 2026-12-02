"""修复 7（P1）单测：manifest 读写下沉到 infrastructure 后的分层守护与 re-export。

验收：
- ``application/`` 与 ``domain/`` 中不得存在 ``import scripts`` / ``from scripts``
  （参照 ``tests/test_s1_domain.py::test_domain_layer_has_no_external_dependencies`` 写法）；
- ``kb_manifest`` 位于 infrastructure 且自身不依赖 scripts；
- ``scripts.ingest`` 保留同名 re-export，既有 import / 测试不破：
  re-export 与 infrastructure 原函数是同一对象，行为一致；
- ``load_manifest`` 对损坏 / 缺失文件返回 ``{}`` 而不抛异常。

不加载模型、不连数据库、不动正式库与 .env。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from config.settings import PROJECT_ROOT
from contexts.medical_qa.infrastructure import kb_manifest as km
from scripts import ingest as ing

pytestmark = pytest.mark.unit

_FORBIDDEN_SCRIPTS_IMPORT = re.compile(
    r"^\s*(from\s+scripts\b|import\s+scripts\b)",
    re.M,
)


def _layer_dirs() -> list[Path]:
    root = PROJECT_ROOT / "contexts" / "medical_qa"
    return [root / "application", root / "domain"]


def test_application_and_domain_never_import_scripts():
    """分层守护：application / domain 不得反向依赖 scripts（修复 7 要求 3）。"""
    checked = 0
    for layer in _layer_dirs():
        for path in sorted(layer.glob("*.py")):
            source = path.read_text(encoding="utf-8")
            assert not _FORBIDDEN_SCRIPTS_IMPORT.search(source), (
                f"{path.relative_to(PROJECT_ROOT)} 出现对 scripts 的依赖"
            )
            checked += 1
    assert checked >= 6, "应至少覆盖 application/__init__.py 与 domain 全部模块"


def test_kb_manifest_module_lives_in_infrastructure_and_is_pure():
    """kb_manifest 位于 infrastructure，且自身不 import scripts。"""
    assert km.__file__ and "infrastructure" in Path(km.__file__).parts
    source = Path(km.__file__).read_text(encoding="utf-8")
    assert not _FORBIDDEN_SCRIPTS_IMPORT.search(source)
    assert hasattr(km, "DEFAULT_MANIFEST_PATH")
    assert km.DEFAULT_MANIFEST_PATH.name == "manifest.json"


def test_scripts_ingest_reexports_same_objects():
    """要求 2：re-export 必须是同一函数对象，既有 `ing.xxx` 用法不破。"""
    for name in (
        "compute_content_hash",
        "kb_version_inputs",
        "compute_kb_version",
        "build_manifest",
        "write_manifest",
        "load_manifest",
    ):
        assert hasattr(ing, name), f"scripts.ingest 缺少 re-export: {name}"
        assert getattr(ing, name) is getattr(km, name), f"{name} 应为直接 re-export"
    assert ing.MANIFEST_VERSION == km.MANIFEST_VERSION


def test_reexported_functions_behave_identically(tmp_path: Path):
    """re-export 的读写往返与版本计算行为一致（含原子写）。"""
    hashes = {"b.pdf": "b" * 64, "a.pdf": "a" * 64}
    assert ing.compute_content_hash(hashes) == km.compute_content_hash(hashes)
    assert ing.compute_kb_version(hashes) == km.compute_kb_version(hashes)

    payload = {"kb_version": "abc", "documents": []}
    target = tmp_path / "config" / "manifest.json"
    ing.write_manifest(payload, target)
    assert not target.with_suffix(".json.tmp").exists(), "临时文件必须被原子替换"
    assert ing.load_manifest(target) == payload
    assert km.load_manifest(target) == payload


def test_load_manifest_never_raises_on_missing_or_broken(tmp_path: Path):
    """要求：读失败一律吞掉返回 {}，S6 刷新绝不因此影响检索。"""
    assert km.load_manifest(tmp_path / "missing.json") == {}
    broken = tmp_path / "broken.json"
    broken.write_text("{not-json", encoding="utf-8")
    assert km.load_manifest(broken) == {}
    assert ing.load_manifest(broken) == {}


def test_build_manifest_from_infrastructure_is_usable(tmp_path: Path):
    """infrastructure 版 build_manifest 可直接被上层/服务端调用（不依赖 scripts）。"""
    from config.settings import get_settings
    from contexts.medical_qa.infrastructure.pdf_loader import (
        DocumentChunk,
        PageText,
        PdfDocument,
    )

    f = tmp_path / "doc.pdf"
    f.write_bytes(b"bytes")
    doc = PdfDocument(
        "doc.pdf", str(f), (PageText("doc.pdf", 1, "内容"),),
        (DocumentChunk("c0", "内容", "doc.pdf", 1, 0),),
    )
    m = km.build_manifest(
        files=[f], hashes={"doc.pdf": "a" * 64}, documents=[doc], chunk_count=1,
        batch_id="b1", created_at="t1", settings=get_settings(),
    )
    assert json.loads(json.dumps(m, ensure_ascii=False)) == m  # 可序列化
    assert len(m["kb_version"]) == 16

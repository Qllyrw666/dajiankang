"""修复 2（P0）单测：kb_version 纳入切分 / 模型 / 集合 / manifest 版本参数。

验收：
- 内容与参数都不变 → 版本不变；
- 只改 chunk_size / 只改 chunk_overlap / 只改 collection → 版本必变；
- embedding_model 参与哈希的是目录名，不得带盘符；
- content_sha256 语义不变（仍只哈希文档清单）。

不加载模型、不连数据库、不动 .env；settings 用内存副本修改。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from config.settings import get_settings
from scripts import ingest as ing

pytestmark = pytest.mark.unit

HASHES = {
    "b.pdf": "b" * 64,
    "a.pdf": "a" * 64,
    "c.pdf": "c" * 64,
}


def test_kb_version_stable_when_content_and_params_unchanged():
    inputs = ing.kb_version_inputs(get_settings())
    assert ing.compute_kb_version(HASHES, inputs) == ing.compute_kb_version(HASHES, inputs)
    # payload 中清单是排序的：字典插入顺序不影响结果
    shuffled = {"c.pdf": HASHES["c.pdf"], "a.pdf": HASHES["a.pdf"], "b.pdf": HASHES["b.pdf"]}
    assert ing.compute_kb_version(shuffled, inputs) == ing.compute_kb_version(HASHES, inputs)


@pytest.mark.parametrize("key,value", [
    ("chunk_size", 600),
    ("chunk_overlap", 100),
    ("collection", "another_collection"),
    ("embedding_model", "bge-m3-other"),
    ("manifest_version", 2),
])
def test_kb_version_changes_when_any_single_param_changes(key, value):
    inputs = ing.kb_version_inputs(get_settings())
    baseline = ing.compute_kb_version(HASHES, inputs)
    changed = {**inputs, key: value}
    assert ing.compute_kb_version(HASHES, changed) != baseline, f"{key} 变化必须改变 kb_version"


@pytest.mark.parametrize("env_key,env_value", [
    ("chunk_size", 600),
    ("chunk_overlap", 100),
    ("milvus_collection", "another_collection"),
])
def test_settings_change_propagates_to_kb_version(env_key, env_value):
    """通过 Settings 改参数 → kb_version_inputs → kb_version 必然传导。"""
    baseline = ing.compute_kb_version(HASHES, ing.kb_version_inputs(get_settings()))
    cfg = get_settings().model_copy(update={env_key: env_value})
    assert ing.compute_kb_version(HASHES, ing.kb_version_inputs(cfg)) != baseline


def test_kb_version_changes_when_document_content_changes():
    inputs = ing.kb_version_inputs(get_settings())
    baseline = ing.compute_kb_version(HASHES, inputs)
    assert ing.compute_kb_version({**HASHES, "a.pdf": "z" * 64}, inputs) != baseline


def test_kb_version_inputs_has_exactly_five_params_and_no_drive_letter():
    cfg = get_settings().model_copy(
        update={"embedding_model_path": Path("D:/anywhere/models/bge-m3")}
    )
    inputs = ing.kb_version_inputs(cfg)
    assert set(inputs) == {
        "manifest_version", "collection", "embedding_model", "chunk_size", "chunk_overlap"
    }
    assert inputs["embedding_model"] == "bge-m3"
    assert ":" not in str(inputs["embedding_model"])
    assert "\\" not in str(inputs["embedding_model"])


def test_model_dir_name_is_portable_across_drives():
    """同一目录名、不同盘符 → kb_version 必须相同（哈希里不得带盘符）。"""
    h = {"a.pdf": "a" * 64}
    cfg_d = get_settings().model_copy(
        update={"embedding_model_path": Path("D:/proj/models/bge-m3")}
    )
    cfg_e = get_settings().model_copy(
        update={"embedding_model_path": Path("E:/other/models/bge-m3")}
    )
    assert ing.compute_kb_version(h, ing.kb_version_inputs(cfg_d)) == ing.compute_kb_version(
        h, ing.kb_version_inputs(cfg_e)
    )


def test_content_sha256_semantics_unchanged():
    """content_sha256 仍只哈希文档清单，与参数无关；kb_version 与之不同。"""
    content_hash = ing.compute_content_hash(HASHES)
    inputs = ing.kb_version_inputs(get_settings())
    other = {**inputs, "chunk_size": 999}
    assert ing.compute_content_hash(HASHES) == content_hash
    # 参数变化不改变 content_sha256，但会改变 kb_version（修复的核心）
    assert ing.compute_kb_version(HASHES, inputs) != ing.compute_kb_version(HASHES, other)
    assert len(ing.compute_kb_version(HASHES, inputs)) == 16
    assert len(content_hash) == 64


def test_build_manifest_exposes_kb_version_inputs(tmp_path: Path):
    """manifest 新增 kb_version_inputs 字段，且能复现 kb_version。"""
    from contexts.medical_qa.infrastructure.pdf_loader import (
        DocumentChunk,
        PageText,
        PdfDocument,
    )

    f = tmp_path / "doc.pdf"
    f.write_bytes(b"pdf-bytes")
    hashes = {"doc.pdf": ing.sha256_file(f)}
    doc = PdfDocument(
        "doc.pdf",
        str(f),
        (PageText("doc.pdf", 1, "内容" * 50),),
        (DocumentChunk("chk_0", "第0块内容", "doc.pdf", 1, 0),),
    )
    manifest = ing.build_manifest(
        files=[f],
        hashes=hashes,
        documents=[doc],
        chunk_count=1,
        batch_id="b1",
        created_at="t1",
        settings=get_settings(),
    )
    assert set(manifest["kb_version_inputs"]) == {
        "manifest_version", "collection", "embedding_model", "chunk_size", "chunk_overlap"
    }
    assert manifest["kb_version"] == ing.compute_kb_version(
        hashes, manifest["kb_version_inputs"]
    )
    assert manifest["content_sha256"] == ing.compute_content_hash(hashes)

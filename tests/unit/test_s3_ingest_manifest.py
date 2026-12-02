"""S3-2 单元测试：入库清单、内容去重与知识库版本标识 manifest。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from config.settings import get_settings
from contexts.medical_qa.infrastructure.pdf_loader import (
    DocumentChunk,
    PageText,
    PdfDocument,
)
from scripts import ingest as ing

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"


def _make_doc(name: str, pages: int, chunks: int) -> PdfDocument:
    p = tuple(PageText(name, i + 1, "内容" * 50) for i in range(pages))
    c = tuple(
        DocumentChunk(f"chk_{i}", f"第{i}块内容", name, 1, i) for i in range(chunks)
    )
    return PdfDocument(name, str(DATA / name), p, c)


def test_sha256_file_is_deterministic(tmp_path: Path):
    f = tmp_path / "a.pdf"
    f.write_bytes(b"hello pdf")
    assert ing.sha256_file(f) == hashlib.sha256(b"hello pdf").hexdigest()
    assert ing.sha256_file(f) == ing.sha256_file(f)


def test_dedupe_by_content(tmp_path: Path):
    a = tmp_path / "a.pdf"
    b = tmp_path / "b.pdf"
    c = tmp_path / "c.pdf"
    a.write_bytes(b"same")
    b.write_bytes(b"same")
    c.write_bytes(b"different")
    kept, dups, hashes = ing.dedupe_by_content([a, b, c])
    assert [p.name for p in kept] == ["a.pdf", "c.pdf"]
    assert dups == ["b.pdf"]
    assert set(hashes) == {"a.pdf", "c.pdf"}


def test_compute_content_hash_changes_when_manifest_changes():
    h1 = ing.compute_content_hash({"a.pdf": "x" * 64})
    h2 = ing.compute_content_hash({"a.pdf": "y" * 64})
    h3 = ing.compute_content_hash({"a.pdf": "x" * 64, "b.pdf": "z" * 64})
    assert h1 != h2 and h1 != h3
    assert len(h1) == 64


def test_select_files_default_sample_and_all():
    sample = ing.select_files(DATA)
    assert len(sample) == len(ing.SAMPLE_FILES) == 5
    assert all(p.is_file() for p in sample)
    all_pdf = ing.select_files(DATA, all_files=True)
    assert len(all_pdf) == 26
    assert len(ing.select_files(DATA, all_files=True, limit=3)) == 3


def test_real_data_has_one_duplicate_pair():
    """data/ 中一对内容完全相同的重复 PDF 必须被去重。"""
    files = ing.select_files(DATA, all_files=True)
    kept, dups, _ = ing.dedupe_by_content(files)
    assert len(kept) == len(files) - 1
    assert len(dups) == 1


def test_build_manifest_fields_and_kb_version(tmp_path: Path):
    f = tmp_path / "doc.pdf"
    f.write_bytes(b"pdf-bytes")
    hashes = {"doc.pdf": ing.sha256_file(f)}
    doc = _make_doc("doc.pdf", 3, 7)
    manifest = ing.build_manifest(
        files=[f],
        hashes=hashes,
        documents=[doc],
        chunk_count=7,
        batch_id="20261201-120000",
        created_at="2026-12-01T12:00:00",
        settings=get_settings(),
        duplicates_skipped=["dup.pdf"],
    )
    content_hash = ing.compute_content_hash(hashes)
    # 修复 2：kb_version 由「参数 + 文档清单」共同决定，不再等于 content_hash[:16]
    assert manifest["kb_version"] == ing.compute_kb_version(
        hashes, manifest["kb_version_inputs"]
    )
    assert manifest["content_sha256"] == content_hash
    assert manifest["batch_id"] == "20261201-120000"
    # 修复 5：document_count / chunk_count 现在是「库内实际值」；
    # 未传 store_state 的兼容分支下与 store_* 一致，且新增两字段必须存在。
    assert manifest["document_count"] == 1 and manifest["chunk_count"] == 7
    assert manifest["store_document_count"] == 1
    assert manifest["store_chunk_count"] == 7
    assert manifest["document_count"] == manifest["store_document_count"]
    assert manifest["chunk_count"] == manifest["store_chunk_count"]
    assert manifest["duplicates_skipped"] == ["dup.pdf"]
    assert manifest["retrieval"]["fusion"] == "rrf"
    assert manifest["retrieval"]["sparse"] == "bm25(app-layer)"
    entry = manifest["documents"][0]
    assert entry["file"] == "doc.pdf" and entry["pages"] == 3 and entry["chunks"] == 7
    assert entry["sha256"] == hashes["doc.pdf"] and entry["has_text"] is True
    assert "kb_version" in manifest and len(manifest["kb_version"]) == 16
    assert set(manifest["kb_version_inputs"]) == {
        "manifest_version", "collection", "embedding_model", "chunk_size", "chunk_overlap"
    }


def test_write_and_load_manifest_roundtrip(tmp_path: Path):
    target = tmp_path / "config" / "manifest.json"
    payload = {"kb_version": "abc123", "batch_id": "b1", "documents": []}
    ing.write_manifest(payload, target)
    assert target.is_file()
    assert not target.with_suffix(".json.tmp").exists(), "临时文件必须被原子替换"
    assert json.loads(target.read_text(encoding="utf-8")) == payload
    assert ing.load_manifest(target)["kb_version"] == "abc123"
    assert ing.load_manifest(tmp_path / "missing.json") == {}


def test_manifest_kb_version_is_stable_for_same_input(tmp_path: Path):
    f = tmp_path / "a.pdf"
    f.write_bytes(b"stable")
    hashes = {"a.pdf": ing.sha256_file(f)}
    assert ing.compute_content_hash(hashes) == ing.compute_content_hash(hashes)

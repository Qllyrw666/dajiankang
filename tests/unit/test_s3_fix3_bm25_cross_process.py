"""修复 3（P0）单测：BM25 与 kb_version 跨进程刷新。

验收：
- 改写 manifest 的 kb_version → 下次 search 触发 BM25 重建（重建计数 +1），
  kb_version 与 Evidence.metadata["kb_version"] 均为新值；
- manifest 指纹未变时**不重复读文件内容**（节流，禁止每次检索读盘）；
- manifest 不存在 / 读失败 → 检索正常，不影响问答；
- kb_version 优先级：manifest 当前值 → 构造注入值 → ""；
- reload() 强制清空 BM25 索引并重读 manifest。

不加载 BGE-M3（注入假 Embeddings）、不连 Neo4j、不动正式库与正式 manifest，
所有 manifest / db 落在 pytest 临时目录。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from config.settings import get_settings
from contexts.medical_qa.infrastructure import document_store as ds_module
from contexts.medical_qa.infrastructure.document_store import DocumentStore
from contexts.medical_qa.infrastructure.milvus_client import MilvusLiteStore
from contexts.medical_qa.infrastructure.pdf_loader import (
    DocumentChunk,
    PageText,
    PdfDocument,
)

pytestmark = pytest.mark.unit


class FakeEmbeddings:
    """确定性 1024 维假向量，按主题区分，避免加载 1.9GB 真实模型。"""

    dimension = 1024

    def ping(self) -> bool:
        return True

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dimension
        if "高血压" in text or "血压" in text:
            v[0] = 1.0
        if "糖尿病" in text:
            v[1] = 1.0
        if "芹菜" in text:
            v[2] = 1.0
        if not any(v):
            v[3] = 1.0
        return v

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


def _make_doc(source: str, specs: list[tuple[str, int]]) -> PdfDocument:
    chunks = tuple(
        DocumentChunk(f"chk_{source}_{i}", content, source, page, i)
        for i, (content, page) in enumerate(specs)
    )
    pages = tuple(
        PageText(source, p, "\n".join(c for c, pg in specs if pg == p))
        for p in sorted({pg for _, pg in specs})
    )
    return PdfDocument(source, source, pages, chunks)


def _write_manifest(path: Path, version: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # 内容长度随版本变化，保证 (mtime_ns, size) 指纹一定变化
    payload = {"manifest_version": 1, "kb_version": version, "note": "x" * len(version)}
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def env(tmp_path: Path):
    """真实临时 Milvus + 假 Embeddings + 临时 manifest，已入库 2 篇。"""
    store = MilvusLiteStore(db_path=tmp_path / "fix3.db", collection="fix3_docs")
    manifest = tmp_path / "manifest.json"
    _write_manifest(manifest, "version-A")
    svc = DocumentStore(
        store=store,  # type: ignore[arg-type]
        embeddings=FakeEmbeddings(),  # type: ignore[arg-type]
        settings=get_settings(),
        kb_version="injected-fallback",
        manifest_path=manifest,
    )
    svc.ingest([
        _make_doc("高血压饮食.pdf", [("高血压患者宜吃芹菜和菠菜", 1)]),
        _make_doc("糖尿病管理.pdf", [("糖尿病患者需要控制总热量", 2)]),
    ])
    yield {"svc": svc, "store": store, "manifest": manifest}
    store.close()


def test_manifest_version_takes_priority_over_injected(env):
    """要求 3：kb_version = manifest 当前值 → 构造注入值 → ""。"""
    svc = env["svc"]
    hits = svc.search("高血压 芹菜", top_k=2)
    assert hits, "首次检索必须正常返回结果"
    assert svc.kb_version == "version-A", "manifest 值优先于构造注入值"
    assert all(h.metadata["kb_version"] == "version-A" for h in hits)


def test_rewrite_manifest_triggers_bm25_rebuild_and_refreshes_version(env):
    """要求 1/4：改写 manifest → 下次 search 重建 + kb_version/Evidence 用新值。"""
    svc = env["svc"]
    first = svc.search("高血压 芹菜", top_k=2)
    assert first
    rebuilds_before = svc.bm25_rebuilds
    assert rebuilds_before >= 1

    _write_manifest(env["manifest"], "version-B-longer")
    second = svc.search("高血压 芹菜", top_k=2)
    assert second
    assert svc.bm25_rebuilds == rebuilds_before + 1, "版本变化必须触发 BM25 重建"
    assert svc.kb_version == "version-B-longer"
    assert all(h.metadata["kb_version"] == "version-B-longer" for h in second)


def test_read_is_throttled_when_manifest_unchanged(env, monkeypatch):
    """要求 1：指纹未变不读文件内容（禁止每次检索读盘）。"""
    svc = env["svc"]
    real_load = ds_module.load_manifest
    calls: list[Path] = []

    def spy_load(path: Path | None = None) -> dict[str, Any]:
        calls.append(path or ds_module.DEFAULT_MANIFEST_PATH)
        return real_load(path)

    monkeypatch.setattr(ds_module, "load_manifest", spy_load)
    svc.search("高血压 芹菜", top_k=2)
    assert len(calls) == 1, "首次检索读一次 manifest"
    svc.search("糖尿病 能量", top_k=2)
    svc.search("芹菜", top_k=2)
    assert len(calls) == 1, "manifest 未变时不得再读文件内容"


def test_manifest_missing_search_still_works(tmp_path: Path):
    """要求 2/3：manifest 不存在 → 检索正常，kb_version 回落注入值。"""
    store = MilvusLiteStore(db_path=tmp_path / "m.db", collection="c")
    try:
        svc = DocumentStore(
            store=store, embeddings=FakeEmbeddings(), settings=get_settings(),  # type: ignore[arg-type]
            kb_version="injected-only",
            manifest_path=tmp_path / "does-not-exist.json",
        )
        svc.ingest([_make_doc("a.pdf", [("高血压宜吃芹菜", 1)])])
        hits = svc.search("高血压 芹菜", top_k=2)
        assert hits and all(h.metadata["kb_version"] == "injected-only" for h in hits)
        assert svc.kb_version == "injected-only"
    finally:
        store.close()


def test_read_failure_is_swallowed_and_only_debug_logged(env, monkeypatch, caplog):
    """要求 2：读 manifest 失败 try/except 吞掉，绝不影响检索。"""
    svc = env["svc"]

    def boom(_path: Path | None = None) -> dict[str, Any]:
        raise RuntimeError("manifest io broken")

    # 重置指纹，强制本次走读文件路径
    svc._manifest_stamp_checked = False
    monkeypatch.setattr(ds_module, "load_manifest", boom)
    with caplog.at_level(logging.DEBUG):
        hits = svc.search("高血压 芹菜", top_k=2)
    assert hits, "读 manifest 失败不得影响检索"
    assert "Traceback" not in caplog.text


def test_reload_clears_bm25_index_and_rereads_manifest(env):
    """要求 5：reload() 强制清空索引并重读 manifest。"""
    svc = env["svc"]
    svc.search("高血压 芹菜", top_k=2)
    assert svc._bm25 is not None, "检索后 BM25 已构建"

    _write_manifest(env["manifest"], "version-C-reloaded")
    svc.reload()
    assert svc._bm25 is None, "reload 必须清空 BM25 索引"
    assert svc._bm25_ids == [] and svc._bm25_rows == {}
    assert svc.kb_version == "version-C-reloaded", "reload 必须重读 manifest 当前值"

    hits = svc.search("高血压 芹菜", top_k=2)
    assert hits and all(h.metadata["kb_version"] == "version-C-reloaded" for h in hits)


def test_kb_version_empty_when_no_manifest_and_no_injection(tmp_path: Path):
    """要求 3：manifest 无值且未注入 → ""。"""
    store = MilvusLiteStore(db_path=tmp_path / "m2.db", collection="c")
    try:
        manifest = tmp_path / "manifest.json"
        manifest.write_text(json.dumps({"manifest_version": 1}), encoding="utf-8")
        svc = DocumentStore(
            store=store, embeddings=FakeEmbeddings(), settings=get_settings(),  # type: ignore[arg-type]
            manifest_path=manifest,
        )
        svc.ingest([_make_doc("a.pdf", [("高血压宜吃芹菜", 1)])])
        assert svc.search("高血压", top_k=2)
        assert svc.kb_version == ""
    finally:
        store.close()

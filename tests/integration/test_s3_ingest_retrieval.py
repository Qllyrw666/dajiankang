"""S3 集成测试：真实 PDF + 真实 BGE-M3 + Milvus Lite 端到端入库与混合检索。

模型实例在 module 级复用，只加载一次；所有 db / manifest 落在 pytest 临时目录，
不污染项目 ``milvus_medical.db`` 与 ``config/manifest.json``。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from config.settings import get_settings
from contexts.medical_qa.domain.enums import SourceType
from contexts.medical_qa.domain.value_objects import Evidence
from contexts.medical_qa.infrastructure.document_store import DocumentStore
from contexts.medical_qa.infrastructure.embedding import BgeM3Embeddings
from contexts.medical_qa.infrastructure.milvus_client import MilvusLiteStore
from scripts import ingest as ing

pytestmark = [pytest.mark.integration, pytest.mark.slow]

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"


@pytest.fixture(scope="module")
def real_env(tmp_path_factory):
    if not (DATA / ing.SAMPLE_FILES[0]).is_file():
        pytest.skip("data/ 样本文献不存在")
    tmp = tmp_path_factory.mktemp("s3_real")
    db_path = tmp / "s3_real.db"
    manifest_path = tmp / "manifest.json"
    settings = get_settings()
    store = MilvusLiteStore(
        db_path=db_path, collection=settings.milvus_collection, settings=settings
    )
    embeddings = BgeM3Embeddings(settings=settings)
    if not embeddings.ping():
        pytest.skip("本地 BGE-M3 模型不可用")

    manifest = ing.run(
        data_dir=DATA,
        manifest_path=manifest_path,
        limit=2,
        settings=settings,
        store=store,
        embeddings=embeddings,
    )
    yield {
        "tmp": tmp,
        "store": store,
        "embeddings": embeddings,
        "manifest": manifest,
        "manifest_path": manifest_path,
        "settings": settings,
    }
    store.close()


def _service(env) -> DocumentStore:
    return DocumentStore(
        store=env["store"],
        embeddings=env["embeddings"],
        settings=env["settings"],
        kb_version=env["manifest"]["kb_version"],
    )


def test_manifest_fields_and_kb_version(real_env):
    m = real_env["manifest"]
    path = real_env["manifest_path"]
    assert path.is_file()
    assert json.loads(path.read_text(encoding="utf-8")) == m
    assert len(m["kb_version"]) == 16 and len(m["content_sha256"]) == 64
    assert m["batch_id"] and m["created_at"]
    # 修复 5：document_count / chunk_count 为「库内实际值」，与 store_* 一致
    assert m["document_count"] == 2
    assert m["chunk_count"] > 0
    assert m["store_document_count"] == 2
    assert m["store_chunk_count"] == m["chunk_count"]
    assert m["document_count"] == m["store_document_count"]
    assert m["retrieval"]["fusion"] == "rrf"
    assert m["retrieval"]["sparse"] == "bm25(app-layer)"
    assert m["duplicates_skipped"] == []
    assert len(m["documents"]) == 2
    for entry in m["documents"]:
        assert entry["sha256"] and entry["pages"] > 0 and entry["chunks"] > 0
        assert entry["has_text"] is True
        assert entry["size_bytes"] > 0


def test_milvus_count_matches_manifest(real_env):
    assert real_env["store"].count() == real_env["manifest"]["chunk_count"]
    rows = real_env["store"].fetch_all(["id", "content", "source_name", "page"])
    assert len(rows) == real_env["manifest"]["chunk_count"]
    assert all(r.get("content") and r.get("source_name") for r in rows)
    assert all(isinstance(r.get("page"), int) for r in rows)


def test_search_returns_traceable_evidence(real_env):
    svc = _service(real_env)
    hits = svc.search("高血压患者的血压监测", top_k=5)
    assert hits, "真实入库后混合检索必须返回结果"
    assert all(isinstance(h, Evidence) for h in hits)
    assert all(h.source_type is SourceType.MEDICAL_DOCUMENT for h in hits)
    assert all(h.is_traceable for h in hits)
    assert all(h.locator.startswith("第") and "页" in h.locator for h in hits)
    assert all(h.score > 0 for h in hits)
    assert all("kb_version" in h.metadata for h in hits)
    expected = {d["file"] for d in real_env["manifest"]["documents"]}
    assert all(h.source_name in expected for h in hits)
    assert all(h.metadata["page"] >= 1 for h in hits)


def test_topk_hits_correct_document(real_env):
    """验收门槛：检索 Top-K 命中正确文档（用文档标题中的独特概念提问）。"""
    svc = _service(real_env)
    first = real_env["manifest"]["documents"][0]["file"]
    hits = svc.search("降钙素基因相关肽 原发性高血压 病情监测", top_k=3)
    assert hits
    assert any(h.source_name == first for h in hits), (
        "Top-3 应命中标题对应的文献，实际: " + str([h.source_name for h in hits])
    )


def test_bm25_and_dense_both_contribute(real_env):
    svc = _service(real_env)
    hits = svc.search("降钙素基因相关肽 糖尿病 能量", top_k=5)
    assert hits
    assert any(h.metadata.get("dense_rank", 0) > 0 for h in hits)
    assert any(h.metadata.get("bm25_rank", 0) > 0 for h in hits), "BM25 侧必须参与 RRF"


def test_repeat_ingest_is_idempotent_and_version_stable(real_env):
    """重复入库：Milvus 行数不变、清单哈希不变（内容未变则 kb_version 不变）。"""
    before = real_env["store"].count()
    old_version = real_env["manifest"]["kb_version"]
    again = ing.run(
        data_dir=DATA,
        manifest_path=real_env["manifest_path"],
        limit=2,
        settings=real_env["settings"],
        store=real_env["store"],
        embeddings=real_env["embeddings"],
    )
    assert again["kb_version"] == old_version
    assert again["chunk_count"] == real_env["manifest"]["chunk_count"]
    assert real_env["store"].count() == before


def test_empty_db_search_does_not_raise(real_env, tmp_path: Path):
    empty = MilvusLiteStore(
        db_path=tmp_path / "empty_real.db",
        collection=real_env["settings"].milvus_collection,
        settings=real_env["settings"],
    )
    try:
        svc = DocumentStore(
            store=empty,
            embeddings=real_env["embeddings"],
            settings=real_env["settings"],
        )
        assert svc.search("高血压", top_k=5) == []
        assert svc.search("", top_k=5) == []
    finally:
        empty.close()


def test_ping(real_env):
    assert _service(real_env).ping() is True

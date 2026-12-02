"""S3-2 / S3-3 单元测试：入库幂等、RRF 融合、Evidence 可追溯与降级。

使用内存假 Embeddings + 临时 Milvus Lite db，不加载 BGE-M3、不联网。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from config.settings import get_settings
from contexts.medical_qa.domain.enums import SourceType
from contexts.medical_qa.domain.ports import DocumentRetrievalPort
from contexts.medical_qa.domain.value_objects import Evidence
from contexts.medical_qa.infrastructure.document_store import (
    DocumentStore,
    rrf_fuse,
    tokenize,
)
from contexts.medical_qa.infrastructure.errors import ServiceUnavailableError
from contexts.medical_qa.infrastructure.milvus_client import MilvusLiteStore
from contexts.medical_qa.infrastructure.pdf_loader import (
    DocumentChunk,
    PageText,
    PdfDocument,
)

pytestmark = pytest.mark.unit


class FakeEmbeddings:
    """可区分主题的确定性假向量；避免加载 1.9GB 的真实模型。"""

    dimension = 1024

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.query_calls = 0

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
        if self.fail:
            raise RuntimeError("fake embedding failure")
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        self.query_calls += 1
        if self.fail:
            raise RuntimeError("fake embedding failure")
        return self._vec(text)


def _make_doc(source: str, specs: list[tuple[str, int]]) -> PdfDocument:
    """specs: [(content, page)]"""
    chunks = tuple(
        DocumentChunk(f"chk_{source}_{i}", content, source, page, i)
        for i, (content, page) in enumerate(specs)
    )
    pages = tuple(
        PageText(source, p, "\n".join(c for c, pg in specs if pg == p))
        for p in sorted({pg for _, pg in specs})
    )
    return PdfDocument(source, source, pages, chunks)


@pytest.fixture
def milvus(tmp_path: Path):
    store = MilvusLiteStore(db_path=tmp_path / "s3_unit.db", collection="test_docs")
    yield store
    store.close()


def _service(milvus: MilvusLiteStore, embeddings: Any = None, **kw) -> DocumentStore:
    return DocumentStore(
        store=milvus,
        embeddings=embeddings or FakeEmbeddings(),  # type: ignore[arg-type]
        settings=get_settings(),
        kb_version="unit-kb-v1",
        **kw,
    )


def test_rrf_fuse_prefers_intersection():
    # 两个 ranking 都含 B（一个第1、一个第2），只含 A（第1）→ B 得分更高
    fused = rrf_fuse([["A", "B"], ["B"]], k=60)
    assert fused["B"] > fused["A"]
    assert abs(fused["B"] - (1 / 61 + 1 / 62)) < 1e-9
    assert abs(fused["A"] - 1 / 61) < 1e-9
    # 完全对称的交叉排名得分必然相等
    symmetric = rrf_fuse([["A", "B"], ["B", "A"]], k=60)
    assert symmetric["A"] == symmetric["B"]
    assert rrf_fuse([[], []], 60) == {}


def test_rrf_k_from_settings():
    svc = _service(MilvusLiteStore(db_path=Path("unused.db")), rrf_k=60)
    assert svc._rrf_k == 60
    assert get_settings().rrf_k == 60


def test_tokenize_filters_punctuation():
    tokens = tokenize("高血压，患者；宜吃 芹菜。\n")
    assert "高血压" in tokens and "芹菜" in tokens
    assert all(not t.isspace() for t in tokens)
    assert tokenize("") == []


def test_satisfies_document_retrieval_port(milvus):
    assert isinstance(_service(milvus), DocumentRetrievalPort)


def test_ingest_writes_chunks_and_is_idempotent(milvus):
    svc = _service(milvus)
    doc = _make_doc(
        "高血压饮食.pdf",
        [("高血压患者宜吃芹菜和菠菜，限制高盐食品", 1), ("高血压的随访与血压监测", 2)],
    )
    first = svc.ingest([doc])
    assert first.chunks == 2 and first.documents == 1
    assert milvus.count() == 2

    second = svc.ingest([doc])
    assert second.chunks == 2
    assert milvus.count() == 2, "重复入库不得累积记录（幂等）"
    rows = milvus.fetch_all(["id", "content"])
    assert len(rows) == 2
    assert {r["id"] for r in rows} == {c.id for c in doc.chunks}


def test_ingest_replaces_only_own_source(milvus):
    svc = _service(milvus)
    a = _make_doc("a.pdf", [("高血压患者宜吃芹菜", 1), ("高血压随访", 2)])
    b = _make_doc("b.pdf", [("糖尿病饮食控制总热量", 3)])
    svc.ingest([a, b])
    assert milvus.count() == 3

    a_changed = _make_doc("a.pdf", [("高血压患者宜吃芹菜（更新版）", 1)])
    svc.ingest([a_changed])
    assert milvus.count() == 2, "旧来源的 2 条应被 1 条替换，b.pdf 保留"
    rows = milvus.fetch_all(["id", "source_name"])
    assert {r["source_name"] for r in rows} == {"a.pdf", "b.pdf"}
    assert all(r["source_name"] != "a.pdf" or r["id"] == a_changed.chunks[0].id for r in rows)


def test_ingest_skips_document_without_text(milvus):
    svc = _service(milvus)
    empty = _make_doc("scan.pdf", [])
    result = svc.ingest([empty])
    assert result.empty and result.skipped_documents == 1
    assert milvus.count() == 0


def test_search_returns_traceable_evidence(milvus):
    svc = _service(milvus)
    svc.ingest(
        [
            _make_doc("高血压饮食.pdf", [("高血压患者宜吃芹菜和菠菜", 1)]),
            _make_doc("糖尿病管理.pdf", [("糖尿病患者需要控制总热量", 2)]),
        ]
    )
    hits = svc.search("高血压 芹菜", top_k=2)
    assert hits and all(isinstance(e, Evidence) for e in hits)
    assert all(e.source_type is SourceType.MEDICAL_DOCUMENT for e in hits)
    assert all(e.is_traceable for e in hits), "来源文件名必须可追溯"
    assert all(e.locator.startswith("第") for e in hits), "页码必须可追溯"
    assert all(e.score > 0 for e in hits)
    assert all("kb_version" in e.metadata for e in hits)
    assert hits[0].source_name == "高血压饮食.pdf"
    assert hits[0].metadata["page"] == 1
    assert hits[0].metadata["dense_rank"] >= 1


def test_bm25_contributes_to_fusion(milvus):
    svc = _service(milvus)
    svc.ingest(
        [
            _make_doc("a.pdf", [("芹菜富含钾适合高血压患者", 1)]),
            _make_doc("b.pdf", [("糖尿病的能量供给计算", 2)]),
        ]
    )
    hits = svc.search("芹菜", top_k=2)
    assert hits
    assert any(h.metadata.get("bm25_rank", 0) > 0 for h in hits), "BM25 侧必须参与 RRF"
    assert hits[0].source_name == "a.pdf"


def test_empty_store_search_returns_empty(tmp_path: Path):
    store = MilvusLiteStore(db_path=tmp_path / "empty.db", collection="test_docs")
    try:
        svc = _service(store)
        assert svc.search("高血压", top_k=5) == []
        assert svc.search("", top_k=5) == []
    finally:
        store.close()


def test_embedding_failure_is_wrapped(milvus):
    svc = _service(milvus, FakeEmbeddings(fail=True))
    with pytest.raises(ServiceUnavailableError) as exc:
        svc.search("高血压")
    assert "fake" not in str(exc.value) and "Traceback" not in str(exc.value)


def test_bm25_failure_degrades_to_dense(milvus, monkeypatch):
    svc = _service(milvus)
    svc.ingest([_make_doc("a.pdf", [("高血压患者宜吃芹菜", 1)])])

    def boom(*_a, **_kw):
        raise ServiceUnavailableError()

    monkeypatch.setattr(milvus, "fetch_all", boom)
    hits = svc.search("高血压 芹菜", top_k=1)
    assert hits, "BM25 不可用时应降级为纯稠密检索，不得影响问答"
    assert hits[0].source_name == "a.pdf"
    assert all(h.metadata.get("bm25_rank", 0) == 0 for h in hits)


def test_ping(milvus):
    assert _service(milvus).ping() is True

    class DeadEmbeddings(FakeEmbeddings):
        def ping(self) -> bool:
            return False

    assert _service(milvus, DeadEmbeddings()).ping() is False

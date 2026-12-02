"""修复 1（P0）单测：入库顺序「先向量化 → 校验 → 删除 → 插入」。

核心断言：
- 向量化失败 / 条数不符时 store.delete 一次都不能被调用（零删除）；
- 删除成功但插入失败 → 抛 ServiceUnavailableError，且 deleted_sources 有值；
- dry_run=True → 无 delete / insert 调用。

不加载 BGE-M3、不连 Neo4j、不使用正式库；全部用内存假实现。
"""

from __future__ import annotations

from typing import Any

import pytest

from config.settings import get_settings
from contexts.medical_qa.infrastructure.document_store import DocumentStore, IngestResult
from contexts.medical_qa.infrastructure.errors import ServiceUnavailableError
from contexts.medical_qa.infrastructure.pdf_loader import (
    DocumentChunk,
    PageText,
    PdfDocument,
)

pytestmark = pytest.mark.unit


class FakeEmbeddings:
    dimension = 1024

    def __init__(self, *, fail: bool = False, short: bool = False) -> None:
        self.fail = fail
        self.short = short
        self.embed_calls = 0

    def ping(self) -> bool:
        return True

    def _vec(self, _text: str) -> list[float]:
        return [1.0] + [0.0] * (self.dimension - 1)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.embed_calls += 1
        if self.fail:
            raise RuntimeError("fake embedding failure")
        vectors = [self._vec(t) for t in texts]
        return vectors[:-1] if self.short and len(vectors) > 1 else vectors

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


class SpyStore:
    """记录 delete / insert 调用的内存假 store；可注入插入失败。

    实现 ``count_by_source`` 以便修复 6 的一致性校验在假 store 上正常通过
    （本文件只验证修复 1 的顺序保证）。
    """

    def __init__(self, *, fail_insert: bool = False) -> None:
        self.delete_calls: list[str] = []
        self.insert_calls: list[int] = []
        self.fail_insert = fail_insert
        self.by_source: dict[str, int] = {}

    def delete(self, ids: list[str] | None = None, *, filter_expr: str | None = None) -> int:
        self.delete_calls.append(str(filter_expr))
        expr = str(filter_expr)
        for source in list(self.by_source):
            if source in expr:
                self.by_source[source] = 0
        return 0

    def insert(self, records: list[dict]) -> int:
        if self.fail_insert:
            raise RuntimeError("fake insert failure")
        self.insert_calls.append(len(records))
        for record in records:
            name = str(record.get("source_name") or "")
            self.by_source[name] = self.by_source.get(name, 0) + 1
        return len(records)

    def count_by_source(self, source: str) -> int:
        return int(self.by_source.get(source, 0))

    def fetch_all(self, *_a: Any, **_kw: Any) -> list[dict]:
        return []

    def ping(self) -> bool:
        return True

    def close(self) -> None:
        return None


def _make_doc(source: str, n: int = 2) -> PdfDocument:
    chunks = tuple(
        DocumentChunk(f"chk_{source}_{i}", f"内容{i}", source, 1, i) for i in range(n)
    )
    pages = (PageText(source, 1, "内容"),)
    return PdfDocument(source, source, pages, chunks)


def _service(store: SpyStore, embeddings: FakeEmbeddings) -> DocumentStore:
    return DocumentStore(
        store=store,  # type: ignore[arg-type]
        embeddings=embeddings,  # type: ignore[arg-type]
        settings=get_settings(),
        kb_version="fix1-test",
    )


def test_embedding_failure_never_deletes():
    store, emb = SpyStore(), FakeEmbeddings(fail=True)
    svc = _service(store, emb)
    with pytest.raises(ServiceUnavailableError):
        svc.ingest([_make_doc("a.pdf")])
    assert store.delete_calls == [], "向量化失败时不得删除任何旧数据"
    assert store.insert_calls == []
    assert emb.embed_calls == 1


def test_vector_count_mismatch_never_deletes():
    store, emb = SpyStore(), FakeEmbeddings(short=True)
    svc = _service(store, emb)
    with pytest.raises(ServiceUnavailableError):
        svc.ingest([_make_doc("a.pdf")])
    assert store.delete_calls == [], "向量条数 != chunk 条数时不得删除"
    assert store.insert_calls == []


def test_insert_failure_is_wrapped_and_reports_deleted_sources():
    store, emb = SpyStore(fail_insert=True), FakeEmbeddings()
    svc = _service(store, emb)
    with pytest.raises(ServiceUnavailableError) as exc:
        svc.ingest([_make_doc("a.pdf"), _make_doc("b.pdf")])
    # 删除已发生、插入失败，异常必须交代「已删除来源清单」
    assert store.delete_calls, "删除应在向量化成功后执行"
    assert store.insert_calls == []
    failure: IngestResult = exc.value.ingest_result  # type: ignore[attr-defined]
    assert failure.failed is True
    assert failure.deleted_sources == ("a.pdf", "b.pdf")
    assert exc.value.deleted_sources == ("a.pdf", "b.pdf")  # type: ignore[attr-defined]


def test_dry_run_does_not_delete_or_insert():
    store, emb = SpyStore(), FakeEmbeddings()
    svc = _service(store, emb)
    result = svc.ingest([_make_doc("a.pdf")], dry_run=True)
    assert store.delete_calls == []
    assert store.insert_calls == []
    assert emb.embed_calls == 1, "dry_run 仍需完成向量化与校验"
    assert result.chunks == 0
    assert result.failed is False
    assert result.deleted_sources == ()


def test_normal_order_is_embed_then_delete_then_insert():
    store, emb = SpyStore(), FakeEmbeddings()
    svc = _service(store, emb)
    result = svc.ingest([_make_doc("a.pdf")])
    assert emb.embed_calls == 1
    assert len(store.delete_calls) == 1
    assert store.insert_calls == [2]
    assert result.chunks == 2
    assert result.failed is False
    assert result.deleted_sources == ("a.pdf",)

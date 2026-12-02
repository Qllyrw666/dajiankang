"""修复 6（P1）单测：入库后按来源核对库内实际行数。

验收：
- mock store 返回错误行数 → IngestResult.mismatch is True，并写 error 日志；
- 行数一致 → mismatch is False；
- scripts/ingest.py 在 mismatch 时以非 0 退出码结束、stdout 简短结论、
  不写 manifest、不打印堆栈。

所有数据库 / manifest 均落在 pytest 临时目录，不动正式库。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from config.settings import get_settings
from contexts.medical_qa.infrastructure.document_store import DocumentStore
from contexts.medical_qa.infrastructure.milvus_client import MilvusLiteStore
from contexts.medical_qa.infrastructure.pdf_loader import (
    DocumentChunk,
    PageText,
    PdfDocument,
)
from scripts import ingest as ing

pytestmark = pytest.mark.unit


class FakeEmbeddings:
    dimension = 1024

    def ping(self) -> bool:
        return True

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[1.0] + [0.0] * (self.dimension - 1) for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0] + [0.0] * (self.dimension - 1)


class WrongCountStore:
    """只实现一致性校验所需接口的假 store；可注入错误行数。"""

    def __init__(self, count: int = 0) -> None:
        self.count_value = count
        self.deleted: list[str] = []

    def delete(self, ids: list[str] | None = None, *, filter_expr: str | None = None) -> int:
        self.deleted.append(str(filter_expr))
        return 0

    def insert(self, records: list[dict]) -> int:
        return len(records)

    def count_by_source(self, source: str) -> int:
        return self.count_value

    def fetch_all(self, *_a: Any, **_kw: Any) -> list[dict]:
        return []

    def ping(self) -> bool:
        return True

    def close(self) -> None:
        return None


def _make_doc(source: str, n: int = 3) -> PdfDocument:
    chunks = tuple(
        DocumentChunk(f"chk_{source}_{i}", f"内容{i}", source, 1, i) for i in range(n)
    )
    return PdfDocument(source, source, (PageText(source, 1, "内容"),), chunks)


def _service(store: WrongCountStore) -> DocumentStore:
    return DocumentStore(
        store=store,  # type: ignore[arg-type]
        embeddings=FakeEmbeddings(),  # type: ignore[arg-type]
        settings=get_settings(),
        kb_version="fix6-test",
    )


def test_mismatch_true_when_store_reports_wrong_row_count(caplog):
    store = WrongCountStore(count=1)  # 期望 3，实际报 1
    with caplog.at_level(logging.ERROR):
        result = _service(store).ingest([_make_doc("a.pdf", 3)])
    assert result.mismatch is True
    assert "a.pdf" in caplog.text
    assert "期望=3" in caplog.text and "实际=1" in caplog.text


def test_mismatch_false_when_row_count_matches():
    store = WrongCountStore(count=3)
    result = _service(store).ingest([_make_doc("a.pdf", 3)])
    assert result.mismatch is False
    assert result.failed is False


def test_mismatch_when_count_query_itself_fails(caplog):
    class Broken(WrongCountStore):
        def count_by_source(self, source: str) -> int:
            raise RuntimeError("count is broken")

    with caplog.at_level(logging.ERROR):
        result = _service(Broken()).ingest([_make_doc("a.pdf")])
    assert result.mismatch is True
    assert "无法完成" in caplog.text


def test_empty_documents_are_consistent():
    result = _service(WrongCountStore()).ingest([])
    assert result.mismatch is False
    assert result.empty


# ---------------- 脚本层：非 0 退出码 / 简短结论 / 不写 manifest ----------------

def test_run_skips_manifest_on_mismatch(tmp_path: Path, monkeypatch):
    """注入一致失败的假 DocumentStore，验证 run() 抛错且不写 manifest。"""
    from contexts.medical_qa.infrastructure.document_store import IngestResult

    class FakeDocStore:
        def __init__(self, **_kw: Any) -> None:
            pass

        def ingest(self, documents: list[PdfDocument]) -> IngestResult:
            return IngestResult(1, 0, 3, ("a.pdf",), mismatch=True)

        def close(self) -> None:
            pass

    monkeypatch.setattr(ing, "DocumentStore", FakeDocStore)
    monkeypatch.setattr(
        ing, "select_files", lambda *a, **kw: [tmp_path / "a.pdf"]
    )
    monkeypatch.setattr(
        ing, "dedupe_by_content", lambda paths: (list(paths), [], {"a.pdf": "a" * 64})
    )
    monkeypatch.setattr(
        ing, "PdfDocumentLoader", lambda **kw: type(
            "L", (), {"load_paths": lambda self, paths: [_make_doc("a.pdf")]}
        )()
    )
    monkeypatch.setattr(ing, "BgeM3Embeddings", lambda **kw: FakeEmbeddings())
    monkeypatch.setattr(ing, "MilvusLiteStore", lambda **kw: WrongCountStore())

    manifest_path = tmp_path / "manifest.json"
    with pytest.raises(ing.IngestConsistencyError):
        ing.run(db_path=tmp_path / "tmp.db", manifest_path=manifest_path)
    assert not manifest_path.exists(), "一致性校验失败时不得写 manifest"


def test_main_returns_nonzero_with_short_stdout_on_mismatch(tmp_path: Path, monkeypatch, capsys):
    def boom(**_kw: Any) -> None:
        raise ing.IngestConsistencyError("入库一致性校验未通过，manifest 未更新；请检查文献库后重试。")

    monkeypatch.setattr(ing, "run", boom)
    code = ing.main(
        ["--db", str(tmp_path / "tmp.db"), "--manifest", str(tmp_path / "manifest.json")]
    )
    out = capsys.readouterr().out
    assert code != 0
    assert "入库失败" in out
    assert "Traceback" not in out
    assert len(out.strip().splitlines()) == 1, "stdout 只给简短结论"


def test_real_temp_milvus_count_by_source(tmp_path: Path):
    """真实临时库：count_by_source 能正确统计（不加载模型，直接写记录）。"""
    store = MilvusLiteStore(db_path=tmp_path / "count.db", collection="c")
    try:
        vec = [1.0] + [0.0] * 1023
        store.insert([
            {"id": "1", "content": "a", "source_name": "a.pdf", "page": 1, "chunk_id": 0, "vector": vec},
            {"id": "2", "content": "b", "source_name": "a.pdf", "page": 1, "chunk_id": 1, "vector": vec},
            {"id": "3", "content": "c", "source_name": "b.pdf", "page": 1, "chunk_id": 0, "vector": vec},
        ])
        assert store.count_by_source("a.pdf") == 2
        assert store.count_by_source("b.pdf") == 1
        assert store.count_by_source("missing.pdf") == 0
    finally:
        store.close()

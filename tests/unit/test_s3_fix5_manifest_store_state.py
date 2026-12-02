"""修复 5（P1）单测：manifest 描述「库当前状态」而非本次入参。

验收：
- ``build_manifest(store_state=...)`` 时 document_count / chunk_count /
  store_document_count / store_chunk_count 全部取库内实际值；
- documents[] 以库内实际来源为准，0 块来源也出现（has_text=false, chunks=0）；
- batch_id / created_at 仍表示最近一次入库批次（由调用方传入，不被覆盖）；
- **核心场景**：真实临时库先入 3 篇、再 ``limit=1`` 入 1 篇 →
  ``store_document_count == 3``（库里仍是 3 篇，manifest 不能只写 1 篇）；
- 不传 store_state 的旧调用保持兼容（既有纯函数单测语义不变）。

复核补强（本批）：run() 反查完整性守护（上限随库内行数放宽、聚合值与库内
总行数交叉校验、读取失败统一包装且不写 manifest），以及 documents[] 历史来源
降级元数据 / 空库 0 块来源的既有口径锁定。

不加载 BGE-M3（注入假 Embeddings）、不连 Neo4j、不动正式库与 .env。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from config.settings import get_settings
from contexts.medical_qa.infrastructure.kb_manifest import (
    aggregate_store_state,
    build_manifest,
)
from contexts.medical_qa.infrastructure.milvus_client import MilvusLiteStore
from contexts.medical_qa.infrastructure.pdf_loader import (
    DocumentChunk,
    PageText,
    PdfDocument,
)
from scripts import ingest as ing

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"


class FakeEmbeddings:
    """确定性 1024 维假向量，避免加载 1.9GB 真实模型。"""

    dimension = 1024

    def ping(self) -> bool:
        return True

    def _vec(self, _text: str) -> list[float]:
        return [1.0] + [0.0] * (self.dimension - 1)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


def _make_doc(name: str, pages: int, chunks: int) -> PdfDocument:
    p = tuple(PageText(name, i + 1, "内容" * 60) for i in range(pages))
    c = tuple(
        DocumentChunk(f"chk_{name}_{i}", f"第{i}块内容：高血压与糖尿病饮食", name, 1, i)
        for i in range(chunks)
    )
    return PdfDocument(name, name, p, c)


def _manifest(tmp_path: Path, **kw) -> dict[str, Any]:
    f = tmp_path / "doc.pdf"
    f.write_bytes(b"pdf-bytes")
    defaults: dict[str, Any] = dict(
        files=[f],
        hashes={"doc.pdf": ing.sha256_file(f)},
        documents=[_make_doc("doc.pdf", 3, 7)],
        chunk_count=7,
        batch_id="20261201-120000",
        created_at="2026-12-01T12:00:00",
        settings=get_settings(),
    )
    defaults.update(kw)
    return build_manifest(**defaults)


# ---------------- 纯函数：库内状态语义 ----------------

def test_aggregate_store_state_counts_rows_by_source():
    rows = [
        {"source_name": "a.pdf", "chunk_id": 0},
        {"source_name": "a.pdf", "chunk_id": 1},
        {"source_name": "b.pdf", "chunk_id": 0},
        {"source_name": "", "chunk_id": 9},
    ]
    assert aggregate_store_state(rows) == {"a.pdf": 2, "b.pdf": 1}
    assert aggregate_store_state([]) == {}


def test_store_state_overrides_counts_with_library_actual_values(tmp_path: Path):
    """本次只入 1 篇，但库里有 3 篇 → manifest 必须写 3 篇（库的当前状态）。"""
    store_state = {"a.pdf": 10, "b.pdf": 20, "c.pdf": 30}
    m = _manifest(tmp_path, store_state=store_state)
    assert m["store_document_count"] == 3
    assert m["store_chunk_count"] == 60
    assert m["document_count"] == 3
    assert m["chunk_count"] == 60
    assert len(m["documents"]) == 3
    assert {e["file"] for e in m["documents"]} == {"a.pdf", "b.pdf", "c.pdf"}


def test_zero_chunk_source_appears_with_has_text_false(tmp_path: Path):
    """0 块来源（本次解析到但库内无记录）也要出现，标 has_text=false,chunks=0。"""
    f = tmp_path / "scan.pdf"
    f.write_bytes(b"scan")
    scan = _make_doc("scan.pdf", 1, 0)  # 无文本层 → 0 块
    m = _manifest(
        tmp_path,
        store_state={"doc.pdf": 7},
        documents=[_make_doc("doc.pdf", 3, 7), scan],
    )
    entries = {e["file"]: e for e in m["documents"]}
    assert entries["doc.pdf"]["has_text"] is True and entries["doc.pdf"]["chunks"] == 7
    assert entries["scan.pdf"]["has_text"] is False and entries["scan.pdf"]["chunks"] == 0
    assert m["store_document_count"] == 1 and m["store_chunk_count"] == 7
    assert m["document_count"] == 2  # documents[] 含 0 块来源
    assert m["chunk_count"] == 7


def test_batch_fields_still_represent_latest_batch(tmp_path: Path):
    m = _manifest(tmp_path, store_state={"x.pdf": 1, "y.pdf": 2})
    assert m["batch_id"] == "20261201-120000"
    assert m["created_at"] == "2026-12-01T12:00:00"


def test_legacy_call_without_store_state_stays_compatible(tmp_path: Path):
    """既有纯函数单测不传 store_state → 旧语义不变，同时新增 store_* 字段。"""
    m = _manifest(tmp_path)
    assert m["document_count"] == 1 and m["chunk_count"] == 7
    assert m["store_document_count"] == 1 and m["store_chunk_count"] == 7
    entry = m["documents"][0]
    assert entry["file"] == "doc.pdf" and entry["chunks"] == 7 and entry["has_text"] is True


def test_new_fields_are_serializable(tmp_path: Path):
    m = _manifest(tmp_path, store_state={"a.pdf": 1})
    assert json.loads(json.dumps(m, ensure_ascii=False)) == m


# ---------------- 核心场景：两次入库，manifest 反映库累计状态 ----------------

def test_run_then_limit1_keeps_store_document_count_at_three(tmp_path: Path):
    """先入 3 篇、再 ``limit=1`` 入 1 篇 → 库里仍是 3 篇，store_document_count==3。"""
    if not (DATA / ing.SAMPLE_FILES[0]).is_file():
        pytest.skip("data/ 样本文献不存在")

    cfg = get_settings()
    db_path = tmp_path / "fix5.db"
    manifest_path = tmp_path / "manifest.json"
    store = MilvusLiteStore(db_path=db_path, collection="fix5_docs", settings=cfg)
    # 替身只需满足 encode/embed 行为；显式 Any 避免与具体适配器类型冲突
    embeddings: Any = FakeEmbeddings()
    try:
        first = ing.run(
            data_dir=DATA, db_path=db_path, manifest_path=manifest_path,
            limit=3, settings=cfg, store=store, embeddings=embeddings,
        )
        assert first["store_document_count"] == 3
        assert first["document_count"] == 3
        first_chunk_count = store.count()
        assert first["store_chunk_count"] == first_chunk_count

        # 第二次只入 1 篇：ingest 按来源删插，其余 2 篇保留在库
        second = ing.run(
            data_dir=DATA, db_path=db_path, manifest_path=manifest_path,
            limit=1, settings=cfg, store=store, embeddings=embeddings,
        )
        assert second["store_document_count"] == 3, "库里仍是 3 篇，manifest 不能只写 1 篇"
        assert second["document_count"] == 3
        assert len(second["documents"]) == 3
        assert second["store_chunk_count"] == store.count() == first_chunk_count
        assert second["chunk_count"] == second["store_chunk_count"]
        assert set(second["documents"][0].keys()) >= {
            "file", "sha256", "size_bytes", "pages", "chunks", "has_text"
        }
        # batch_id 仍表示最近一次批次
        assert second["batch_id"] and second["created_at"]
        # 落盘内容与返回值一致
        assert json.loads(manifest_path.read_text(encoding="utf-8")) == second
    finally:
        store.close()


# ---------------- 复核补强（本批）：run() 反查完整性守护 ----------------

def _run_store(tmp_path: Path, name: str):
    """真实临时库 + 假向量；不加载 BGE-M3、不连 Neo4j、不动正式库。"""
    cfg = get_settings()
    store = MilvusLiteStore(
        db_path=tmp_path / name, collection="fix5_recheck", settings=cfg
    )
    return cfg, store


def test_run_fetch_all_limit_tracks_store_count(tmp_path: Path, monkeypatch):
    """反查上限随库内真实行数放宽，不被 fetch_all 默认 1 万条静默截断。

    模拟一个大库（count 报 12_000 行）：传给 fetch_all 的 limit 必须 > 12_000，
    且聚合值与库内行数不符时按「不完整」拒绝写 manifest。
    """
    if not (DATA / ing.SAMPLE_FILES[0]).is_file():
        pytest.skip("data/ 样本文献不存在")

    cfg, store = _run_store(tmp_path, "limit.db")
    manifest_path = tmp_path / "manifest.json"
    seen_limits: list[int] = []
    original_fetch_all = store.fetch_all

    def spy_fetch_all(fields=None, **kw):
        seen_limits.append(int(kw.get("limit", 0)))
        return original_fetch_all(fields, **kw)

    monkeypatch.setattr(store, "fetch_all", spy_fetch_all)
    monkeypatch.setattr(store, "count", lambda: 12_000)  # 模拟超过默认上限的大库
    try:
        with pytest.raises(ing.IngestConsistencyError) as exc:
            ing.run(
                data_dir=DATA, manifest_path=manifest_path, limit=1,
                settings=cfg, store=store,
                embeddings=FakeEmbeddings(),  # type: ignore[arg-type]
            )
        assert seen_limits, "run() 必须通过 fetch_all 反查库状态"
        assert seen_limits[-1] >= 12_001, "反查上限必须随库内行数放宽"
        assert "不完整" in str(exc.value)
        assert not manifest_path.exists(), "反查不完整时不得写 manifest"
    finally:
        store.close()


def test_run_rejects_incomplete_store_state_and_keeps_previous_manifest(
    tmp_path: Path, monkeypatch
):
    """库内行数 != 反查聚合（截断 / 丢行 / 空 source_name）→ 抛错、不覆盖已有 manifest。"""
    if not (DATA / ing.SAMPLE_FILES[0]).is_file():
        pytest.skip("data/ 样本文献不存在")

    cfg, store = _run_store(tmp_path, "incomplete.db")
    manifest_path = tmp_path / "manifest.json"
    embeddings: Any = FakeEmbeddings()
    try:
        first = ing.run(
            data_dir=DATA, manifest_path=manifest_path, limit=1,
            settings=cfg, store=store, embeddings=embeddings,
        )
        assert manifest_path.is_file()
        real_total = store.count()
        monkeypatch.setattr(store, "count", lambda: real_total + 1)  # 模拟反查漏掉一行
        with pytest.raises(ing.IngestConsistencyError) as exc:
            ing.run(
                data_dir=DATA, manifest_path=manifest_path, limit=1,
                settings=cfg, store=store, embeddings=embeddings,
            )
        assert "不完整" in str(exc.value) and "manifest 未更新" in str(exc.value)
        assert json.loads(manifest_path.read_text(encoding="utf-8")) == first, (
            "反查不完整时绝不覆盖已写出的 manifest"
        )
    finally:
        store.close()


def test_run_wraps_store_state_read_failure(tmp_path: Path, monkeypatch):
    """反查/统计抛错 → 统一 IngestConsistencyError，不写 manifest、不泄露内部异常。"""
    if not (DATA / ing.SAMPLE_FILES[0]).is_file():
        pytest.skip("data/ 样本文献不存在")

    cfg, store = _run_store(tmp_path, "readfail.db")
    manifest_path = tmp_path / "manifest.json"

    def boom():
        raise RuntimeError("internal milvus detail")

    monkeypatch.setattr(store, "count", boom)
    try:
        with pytest.raises(ing.IngestConsistencyError) as exc:
            ing.run(
                data_dir=DATA, manifest_path=manifest_path, limit=1,
                settings=cfg, store=store,
                embeddings=FakeEmbeddings(),  # type: ignore[arg-type]
            )
        assert "读取失败" in str(exc.value) and "manifest 未更新" in str(exc.value)
        assert "internal milvus detail" not in str(exc.value)
        assert not manifest_path.exists()
    finally:
        store.close()


# ---------------- 复核补强（本批）：documents[] 口径锁定 ----------------

def test_store_only_source_is_listed_with_degraded_metadata(tmp_path: Path):
    """库内历史来源（不在本次入参）也进 documents[]；无本次文件信息时降级为空/0。

    这是「manifest 描述库当前状态」的既有降级行为，本批只补测试锁定，不改语义。
    """
    m = _manifest(tmp_path, store_state={"doc.pdf": 7, "history.pdf": 3})
    entries = {e["file"]: e for e in m["documents"]}
    assert set(entries) == {"doc.pdf", "history.pdf"}
    assert entries["doc.pdf"]["chunks"] == 7
    assert entries["history.pdf"]["chunks"] == 3
    assert entries["history.pdf"]["has_text"] is True
    assert entries["history.pdf"]["sha256"] == ""
    assert entries["history.pdf"]["size_bytes"] == 0
    assert entries["history.pdf"]["pages"] == 0
    assert m["store_document_count"] == 2 and m["store_chunk_count"] == 10
    assert m["document_count"] == 2 and m["chunk_count"] == 10


def test_empty_store_state_keeps_zero_chunk_source(tmp_path: Path):
    """空库 + 本次 0 块来源：store_* 为库内实际值 0，documents[] 仍列出该来源。

    口径说明（既有已验收语义，本批不改动）：``document_count`` 是 documents[]
    长度，``store_document_count`` 是库内实际来源数；存在 0 块来源时二者可以不等。
    """
    m = _manifest(
        tmp_path,
        store_state={},
        documents=[_make_doc("doc.pdf", 3, 0)],
        chunk_count=0,
    )
    assert m["store_document_count"] == 0 and m["store_chunk_count"] == 0
    assert m["document_count"] == 1 and m["chunk_count"] == 0
    assert len(m["documents"]) == 1
    entry = m["documents"][0]
    assert entry["has_text"] is False and entry["chunks"] == 0

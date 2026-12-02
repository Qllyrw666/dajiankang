"""S3-1 单元测试：PDF 文本抽取与切分（不依赖外部服务）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from config.settings import get_settings
from contexts.medical_qa.infrastructure.errors import (
    ConfigurationError,
    ServiceUnavailableError,
)
from contexts.medical_qa.infrastructure.pdf_loader import (
    DocumentChunk,
    PageText,
    PdfDocumentLoader,
    clean_text,
    make_chunk_id,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
SMALL_PDF = ROOT / "data" / "降钙素基因相关肽在原发性高血压病情监测中的作用_NormalPdf.pdf"


def test_clean_text_removes_control_chars_and_soft_breaks():
    raw = "高血压\x01患者\n宜吃\n芹菜  和\t菠菜\n\n\n糖尿病"
    cleaned = clean_text(raw)
    assert "\x01" not in cleaned
    assert "患者宜吃芹菜 和 菠菜" in cleaned
    assert "高血压" in cleaned and "糖尿病" in cleaned
    assert "\n\n\n" not in cleaned


def test_make_chunk_id_is_deterministic_and_stable():
    a = make_chunk_id("文献.pdf", 3, 12)
    b = make_chunk_id("文献.pdf", 3, 12)
    c = make_chunk_id("文献.pdf", 3, 13)
    assert a == b
    assert a != c
    assert a.startswith("chk_") and len(a) <= 64


def test_invalid_split_params_rejected():
    with pytest.raises(ConfigurationError):
        PdfDocumentLoader(chunk_size=100, chunk_overlap=100)
    with pytest.raises(ConfigurationError):
        PdfDocumentLoader(chunk_size=0)


def test_split_pages_keeps_page_and_skips_empty():
    loader = PdfDocumentLoader(chunk_size=200, chunk_overlap=40)
    pages = [
        PageText("a.pdf", 1, ""),
        PageText("a.pdf", 2, "高血压是一种常见慢性病。" * 30),
        PageText("a.pdf", 3, "短"),
    ]
    chunks = loader.split_pages(pages)
    assert chunks and all(isinstance(c, DocumentChunk) for c in chunks)
    assert {c.page for c in chunks} == {2}
    assert all(c.source_name == "a.pdf" for c in chunks)
    assert [c.chunk_id for c in chunks] == list(range(len(chunks)))
    assert all(len(c.content) >= 20 for c in chunks)
    assert all(len(c.content) <= 260 for c in chunks), "切分长度不得明显超过 chunk_size"
    assert all(c.locator == "第2页" for c in chunks)


def test_split_pages_ids_are_deterministic():
    pages = [PageText("a.pdf", 1, "糖尿病饮食管理需要注意总热量与营养均衡。" * 40)]
    a = PdfDocumentLoader().split_pages(pages)
    b = PdfDocumentLoader().split_pages(pages)
    assert [c.id for c in a] == [c.id for c in b]


def test_chunk_to_record_shape():
    chunk = DocumentChunk("chk_x", "内容", "a.pdf", 7, 3)
    rec = chunk.to_record([0.1] * 1024)
    assert rec["id"] == "chk_x" and rec["page"] == 7 and rec["chunk_id"] == 3
    assert len(rec["vector"]) == 1024


@pytest.mark.skipif(not SMALL_PDF.is_file(), reason="真实样本 PDF 不存在")
def test_load_real_pdf_is_traceable():
    settings = get_settings()
    loader = PdfDocumentLoader()
    doc = loader.load_pdf(SMALL_PDF)
    assert loader.chunk_size == settings.chunk_size
    assert loader.chunk_overlap == settings.chunk_overlap
    assert doc.source_name == SMALL_PDF.name
    assert doc.page_count >= 1 and doc.has_text
    assert [p.page for p in doc.pages] == list(range(1, doc.page_count + 1))
    assert all(p.source_name == SMALL_PDF.name for p in doc.pages)
    assert doc.chunk_count > 0
    assert all(1 <= c.page <= doc.page_count for c in doc.chunks)
    assert all(c.content.strip() for c in doc.chunks)
    assert all(c.locator.startswith("第") for c in doc.chunks)


@pytest.mark.skipif(not SMALL_PDF.is_file(), reason="真实样本 PDF 不存在")
def test_load_real_pdf_twice_same_ids():
    loader = PdfDocumentLoader()
    first = loader.load_pdf(SMALL_PDF)
    second = loader.load_pdf(SMALL_PDF)
    assert [c.id for c in first.chunks] == [c.id for c in second.chunks]


def test_missing_file_raises_wrapped_error(tmp_path: Path):
    loader = PdfDocumentLoader()
    with pytest.raises(ServiceUnavailableError) as exc:
        loader.load_pdf(tmp_path / "not_exist.pdf")
    assert "Traceback" not in str(exc.value)
    assert str(tmp_path) not in str(exc.value)


def test_broken_pdf_raises_wrapped_error(tmp_path: Path):
    broken = tmp_path / "broken.pdf"
    broken.write_text("this is not a pdf", encoding="utf-8")
    with pytest.raises(ServiceUnavailableError):
        PdfDocumentLoader().load_pdf(broken)


def test_no_text_layer_returns_empty_chunks(monkeypatch, tmp_path: Path):
    """扫描件（get_text 全空）不得抛异常，返回空 chunks。"""
    fake_pdf = tmp_path / "scan.pdf"
    fake_pdf.write_bytes(b"%PDF-1.4 fake")

    class FakePage:
        def get_text(self) -> str:
            return ""

    class FakeDoc:
        def __iter__(self):
            return iter([FakePage(), FakePage()])

        def close(self) -> None:
            pass

    import pymupdf

    monkeypatch.setattr(pymupdf, "open", lambda _p: FakeDoc())
    doc = PdfDocumentLoader().load_pdf(fake_pdf)
    assert doc.page_count == 2
    assert doc.chunks == ()
    assert not doc.has_text


def test_load_paths_skips_broken_files(tmp_path: Path):
    good_ok = SMALL_PDF.is_file()
    broken = tmp_path / "broken.pdf"
    broken.write_text("bad", encoding="utf-8")
    paths = ([SMALL_PDF] if good_ok else []) + [broken]
    docs = PdfDocumentLoader().load_paths(paths)
    assert len(docs) == (1 if good_ok else 0), "单篇失败不应影响其他文献（12.2）"

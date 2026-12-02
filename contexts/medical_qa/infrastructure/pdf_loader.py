"""PDF 文本抽取与切分（S3-1）。

职责边界：只负责「文件 → 带来源/页码的文本块」，不做向量化、不写数据库。

设计约束：
- 保留 ``source_name``（原始文件名）与 ``page``（1-based），满足 14.8 来源可追溯；
- 按页切分，页内使用 ``RecursiveCharacterTextSplitter``（中文分隔符），
  参数全部来自 ``Settings``（chunk_size=500 / chunk_overlap=80）；
- chunk 主键由「文件名 + 页码 + 序号」确定性哈希生成，重复解析结果一致（入库幂等的基础）；
- 空页 / 无文本层（扫描件）/ 过短片段直接跳过，不抛异常；
- 所有外部库异常统一包装为 InfrastructureError 子类，不泄露路径与堆栈（12.1 / 14.15）。
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

from config.logging_config import get_logger
from config.settings import Settings, get_settings

from .errors import ConfigurationError, ServiceUnavailableError

logger = get_logger(__name__)

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_CJK_SOFT_BREAK = re.compile(r"(?<=[\u4e00-\u9fff])\n(?=[\u4e00-\u9fff])")
_SEPARATORS: tuple[str, ...] = ("\n\n", "\n", "。", "；", "，", "、", " ", "")


@dataclass(frozen=True)
class PageText:
    """单页文本。page 为 1-based 页码。"""

    source_name: str
    page: int
    text: str


@dataclass(frozen=True)
class DocumentChunk:
    """一个可入库的文本块。id 为确定性主键；chunk_id 为文档内顺序号。"""

    id: str
    content: str
    source_name: str
    page: int
    chunk_id: int

    @property
    def locator(self) -> str:
        return f"第{self.page}页"

    def to_record(self, vector: Sequence[float]) -> dict:
        """转换为 MilvusLiteStore.insert 所需的记录结构。"""
        return {
            "id": self.id,
            "content": self.content,
            "source_name": self.source_name,
            "page": int(self.page),
            "chunk_id": int(self.chunk_id),
            "vector": list(vector),
        }


@dataclass(frozen=True)
class PdfDocument:
    """一篇文献的解析结果。"""

    source_name: str
    path: str
    pages: tuple[PageText, ...]
    chunks: tuple[DocumentChunk, ...]

    @property
    def page_count(self) -> int:
        return len(self.pages)

    @property
    def chunk_count(self) -> int:
        return len(self.chunks)

    @property
    def char_count(self) -> int:
        return sum(len(p.text) for p in self.pages)

    @property
    def has_text(self) -> bool:
        return bool(self.chunks)


def clean_text(text: str) -> str:
    """PDF 文本清洗：控制字符、中文软换行、多余空白。"""
    normalized = unicodedata.normalize("NFKC", text or "")
    normalized = _CONTROL_CHARS.sub(" ", normalized)
    normalized = _CJK_SOFT_BREAK.sub("", normalized)
    normalized = re.sub(r"[ \t]+", " ", normalized)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return normalized.strip()


def make_chunk_id(source_name: str, page: int, seq: int) -> str:
    """确定性主键；同一 (文件名, 页码, 序号) 永远得到同一 id。"""
    raw = f"{source_name}|{page}|{seq}"
    return "chk_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


class PdfDocumentLoader:
    """PDF → PageText / DocumentChunk。构造不触发 IO。"""

    def __init__(
        self,
        *,
        chunk_size: int | None = None,
        chunk_overlap: int | None = None,
        min_chunk_chars: int = 20,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._chunk_size = (
            self._settings.chunk_size if chunk_size is None else int(chunk_size)
        )
        self._chunk_overlap = (
            self._settings.chunk_overlap if chunk_overlap is None else int(chunk_overlap)
        )
        self._min_chunk_chars = int(min_chunk_chars)
        if self._chunk_size <= 0 or self._chunk_overlap < 0:
            raise ConfigurationError("切分参数不合法，系统已拒绝执行。")
        if self._chunk_overlap >= self._chunk_size:
            raise ConfigurationError("切分重叠长度不能超过块大小。")

    @property
    def chunk_size(self) -> int:
        return self._chunk_size

    @property
    def chunk_overlap(self) -> int:
        return self._chunk_overlap

    def _splitter(self):
        # 延迟导入，便于单测替换与领域层零依赖守护
        from langchain_text_splitters import RecursiveCharacterTextSplitter

        return RecursiveCharacterTextSplitter(
            chunk_size=self._chunk_size,
            chunk_overlap=self._chunk_overlap,
            separators=list(_SEPARATORS),
            length_function=len,
        )

    def split_pages(self, pages: Sequence[PageText]) -> tuple[DocumentChunk, ...]:
        """按页切分；跳过空页与过短片段，页码始终来自原始页。"""
        splitter = self._splitter()
        chunks: list[DocumentChunk] = []
        seq = 0
        for page in pages:
            text = clean_text(page.text)
            if len(text) < self._min_chunk_chars:
                continue
            for piece in splitter.split_text(text):
                content = piece.strip()
                if len(content) < self._min_chunk_chars:
                    continue
                chunks.append(
                    DocumentChunk(
                        id=make_chunk_id(page.source_name, page.page, seq),
                        content=content,
                        source_name=page.source_name,
                        page=int(page.page),
                        chunk_id=seq,
                    )
                )
                seq += 1
        return tuple(chunks)

    def load_pdf(self, path: Path | str) -> PdfDocument:
        """解析单个 PDF；无文本层时返回空 chunks（不抛异常）。"""
        file_path = Path(path)
        if not file_path.is_file():
            raise ServiceUnavailableError("文献文件不可用，服务暂时不可用。")
        source_name = file_path.name
        # pymupdf 在函数内延迟导入（避免未安装时影响模块导入）；
        # 其 Document 类型无法在顶层静态引用，故此处显式标注为 Any。
        doc: Any = None
        try:
            import pymupdf

            doc = pymupdf.open(str(file_path))
            pages = tuple(
                PageText(source_name=source_name, page=i + 1, text=page.get_text())
                for i, page in enumerate(doc)
            )
        except Exception as exc:
            logger.warning("PDF 解析失败: %s", type(exc).__name__)
            raise ServiceUnavailableError("文献解析失败，服务暂时不可用。") from None
        finally:
            if doc is not None:
                try:
                    doc.close()
                except Exception:
                    pass
        return PdfDocument(
            source_name=source_name,
            path=str(file_path),
            pages=pages,
            chunks=self.split_pages(pages),
        )

    def load_paths(self, paths: Iterable[Path | str]) -> list[PdfDocument]:
        """批量解析；单篇失败不影响其他文献（12.2 容错），仅记录日志。"""
        documents: list[PdfDocument] = []
        for path in paths:
            try:
                documents.append(self.load_pdf(path))
            except ServiceUnavailableError as exc:
                logger.warning("跳过无法解析的文献: %s", str(exc))
        return documents


__all__ = [
    "PdfDocumentLoader",
    "PdfDocument",
    "PageText",
    "DocumentChunk",
    "clean_text",
    "make_chunk_id",
]

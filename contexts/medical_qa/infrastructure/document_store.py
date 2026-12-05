"""文献入库与混合检索（S3-2 / S3-3），实现 ``DocumentRetrievalPort``。

链路：
- 入库：``PdfDocument`` → BGE-M3 批量向量化 → Milvus Lite（含来源/页码元数据）；
  每个来源先删后插，chunk 主键确定性，因此重复入库幂等。
- 检索：Milvus 稠密 Top-N + 应用层 BM25（jieba 分词）Top-N → **RRF 融合**（k=60）
  → 返回可追溯 ``Evidence``（source_name / 页码 locator / 融合分 / 排名元数据）。

容错（12.1 / 12.2 / 12.6）：
- 空库 / 集合不存在 → 返回空列表，不报错；
- BM25 索引构建失败 → 降级为纯稠密检索，不影响问答；
- 依赖故障统一抛 ``ServiceUnavailableError``，由 S5 降级链捕获，不泄露内部信息。
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from config.logging_config import get_logger
from config.settings import Settings, get_settings
from contexts.medical_qa.domain.enums import SourceType
from contexts.medical_qa.domain.value_objects import Evidence

from .embedding import BgeM3Embeddings
from .errors import ServiceUnavailableError
from .kb_manifest import DEFAULT_MANIFEST_PATH, load_manifest
from .milvus_client import MilvusLiteStore
from .pdf_loader import DocumentChunk, PdfDocument

logger = get_logger(__name__)

_INSERT_BATCH = 128
_CANDIDATE_FACTOR = 4
_MIN_TOKEN_CHARS = 1
_PUNCT = re.compile(r"^[\s\W_]+$", re.UNICODE)


@dataclass(frozen=True)
class IngestResult:
    """一次入库的结果摘要。

    - ``failed``：删除成功但插入失败。此时 ``ingest()`` 抛 ``ServiceUnavailableError``，
      失败态结果同时挂在该异常的 ``ingest_result`` / ``deleted_sources`` 上；
    - ``deleted_sources``：本次已执行删除的来源清单（修复 1）；
    - ``mismatch``：入库后按来源核对实际行数与期望不一致（修复 6）。
    """

    documents: int
    skipped_documents: int
    chunks: int
    sources: tuple[str, ...]
    failed: bool = False
    deleted_sources: tuple[str, ...] = ()
    mismatch: bool = False

    @property
    def empty(self) -> bool:
        return self.chunks == 0


def tokenize(text: str) -> list[str]:
    """中文分词（jieba），过滤空白与纯标点；BM25 与查询共用同一分词器。"""
    import jieba

    tokens = []
    for word in jieba.lcut((text or "").lower()):
        w = word.strip()
        if len(w) < _MIN_TOKEN_CHARS or _PUNCT.match(w):
            continue
        tokens.append(w)
    return tokens


def rrf_fuse(rankings: Iterable[Sequence[str]], k: int = 60) -> dict[str, float]:
    """Reciprocal Rank Fusion：score(d) = Σ 1 / (k + rank_i(d))。"""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, doc_id in enumerate(ranking, start=1):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (float(k) + rank)
    return scores


def _filter_value(value: str) -> str:
    """Milvus filter 字符串字面量（json.dumps 处理引号与反斜杠）。"""
    return json.dumps(str(value), ensure_ascii=False)


class DocumentStore:
    """文献库适配器：既是入库器，也是 ``DocumentRetrievalPort`` 的实现。"""

    def __init__(
        self,
        *,
        store: MilvusLiteStore | None = None,
        embeddings: BgeM3Embeddings | None = None,
        settings: Settings | None = None,
        rrf_k: int | None = None,
        candidate_factor: int = _CANDIDATE_FACTOR,
        kb_version: str = "",
        manifest_path: Path | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._store = store or MilvusLiteStore(settings=self._settings)
        self._embeddings = embeddings or BgeM3Embeddings(settings=self._settings)
        self._rrf_k = int(rrf_k if rrf_k is not None else self._settings.rrf_k)
        self._candidate_factor = max(1, int(candidate_factor))
        # 构造注入值只是兜底；运行时以 manifest 当前值为准（修复 3）
        self._injected_kb_version = str(kb_version or "")
        self._kb_version = self._injected_kb_version
        self._manifest_path = Path(manifest_path) if manifest_path is not None else DEFAULT_MANIFEST_PATH
        self._bm25: Any | None = None
        self._bm25_ids: list[str] = []
        self._bm25_rows: dict[str, dict] = {}
        # BM25 首次构建约 2s（全量取行 + jieba 分词）：预热线程与首问并发时必须
        # 只构建一份，否则 CPU / 内存翻倍、两边的等待都更长（评审 §4.5）。
        self._bm25_lock = threading.Lock()
        # manifest 探测节流：mtime_ns + size 指纹；指纹未变不读文件内容
        self._manifest_stamp: tuple[int, int] | None = None
        self._manifest_stamp_checked = False
        # 供单测观测刷新次数
        self.bm25_rebuilds = 0

    @property
    def store(self) -> MilvusLiteStore:
        return self._store

    @property
    def embeddings(self) -> BgeM3Embeddings:
        return self._embeddings

    @property
    def kb_version(self) -> str:
        """当前生效的知识库版本：manifest 当前值 → 构造注入值 → ``""``。

        由 :meth:`_ensure_bm25_fresh` / :meth:`reload` 刷新，本身不读盘。
        """
        return self._kb_version

    @property
    def manifest_path(self) -> Path:
        return self._manifest_path

    # ---------------- manifest 版本探测（修复 3，跨进程刷新） ----------------

    def _read_manifest_version(self) -> str:
        """读 manifest 的 kb_version；任何失败返回 ``""``（由调用方吞掉）。"""
        data = load_manifest(self._manifest_path)
        return str(data.get("kb_version") or "")

    def _ensure_bm25_fresh(self) -> None:
        """在每次检索前核对 manifest 版本，变化时使 BM25 索引失效并更新版本。

        节流策略：**mtime_ns + size 指纹**。每次检索只做一次 ``stat``（不涉及
        文件内容读取），指纹未变直接返回；指纹变化才读一次 manifest。
        这样既满足「禁止每次检索读盘」，又不会像固定 TTL 那样人为延迟
        「独立进程灌文献后服务端 BM25 生效」——那是本 P0 修复的核心目标。

        读 manifest 失败一律 try/except 吞掉，只记 debug，绝不影响检索。
        """
        try:
            stat = self._manifest_path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
            if self._manifest_stamp_checked and stamp == self._manifest_stamp:
                return  # 指纹未变：不读文件内容
            self._manifest_stamp = stamp
            self._manifest_stamp_checked = True
            current = self._read_manifest_version() or self._injected_kb_version or ""
            if current != self._kb_version:
                self._kb_version = current
                self._invalidate_bm25()
                logger.debug("检测到知识库版本变化，BM25 索引已失效: %s", current)
        except Exception as exc:  # 缺失 / 损坏 / 权限 / 并发写 —— 全部忽略
            logger.debug("manifest 版本探测跳过: %s", type(exc).__name__)

    def reload(self) -> None:
        """强制失效 BM25 并重读 manifest（供 S6 lifespan / health 调用）。"""
        self._invalidate_bm25()
        self._manifest_stamp = None
        self._manifest_stamp_checked = False
        try:
            self._kb_version = self._read_manifest_version() or self._injected_kb_version or ""
        except Exception as exc:
            logger.debug("reload 读取 manifest 跳过: %s", type(exc).__name__)
            self._kb_version = self._injected_kb_version or ""

    # ---------------- 入库（S3-2） ----------------

    def ingest(
        self, documents: Sequence[PdfDocument], *, dry_run: bool = False
    ) -> IngestResult:
        """先向量化 → 校验条数 → 删除 → 分批插入（修复 1：P0 入库顺序）。

        - 向量化失败或条数不符：**不执行任何删除**，库与 ``config/manifest.json``
          保持原状，避免 S5 按旧 kb_version 命中「半空」的库；
        - ``dry_run=True``：只做向量化与条数校验，不删不插；
        - 删除成功但插入失败：抛 ``ServiceUnavailableError``，error 日志记录
          「已删除来源清单」，失败态 ``IngestResult``（failed / deleted_sources）
          挂在异常的 ``ingest_result`` 与 ``deleted_sources`` 上；
        - 正常完成后按来源核对库内实际行数（修复 6，见 ``_verify_consistency``）。
        """
        if not documents:
            return IngestResult(0, 0, 0, ())

        all_sources = sorted({d.source_name for d in documents})
        chunks = [chunk for doc in documents for chunk in doc.chunks]
        skipped = sum(1 for doc in documents if not doc.has_text)
        deleted_sources = tuple(all_sources)

        def result(written: int, **flags) -> IngestResult:
            return IngestResult(
                documents=len(documents) - skipped,
                skipped_documents=skipped,
                chunks=written,
                sources=tuple(all_sources),
                **flags,
            )

        # 1) 先向量化全部 chunk（失败时零删除，本次修复的核心保证）
        vectors: list[list[float]] = []
        if chunks:
            try:
                vectors = self._embeddings.embed_documents([c.content for c in chunks])
            except ServiceUnavailableError:
                raise
            except Exception as exc:
                logger.warning("文献向量化失败: %s", type(exc).__name__)
                raise ServiceUnavailableError() from None
            if len(vectors) != len(chunks):
                logger.error(
                    "文献向量化条数不一致: 期望=%s 实际=%s", len(chunks), len(vectors)
                )
                raise ServiceUnavailableError("文献向量化结果不完整，服务暂时不可用。")

        # 2) dry_run：只向量化与校验，不删不插
        if dry_run:
            return result(0)

        # 3) 向量化成功后才删除旧记录（含文档变为无文本层的情况）
        try:
            for source in all_sources:
                self._store.delete(filter_expr=f"source_name == {_filter_value(source)}")
        except ServiceUnavailableError:
            raise
        except Exception as exc:
            logger.warning("Milvus 清理旧记录失败: %s", type(exc).__name__)
            raise ServiceUnavailableError() from None

        # 4) 分批插入；删除已成功，任何失败都必须把「已删除来源清单」交代清楚
        written = 0
        if chunks:
            records = [c.to_record(v) for c, v in zip(chunks, vectors)]
            try:
                for start in range(0, len(records), _INSERT_BATCH):
                    written += self._store.insert(records[start : start + _INSERT_BATCH])
            except Exception as exc:
                logger.warning("文献写入失败: %s", type(exc).__name__)
                logger.error("已删除来源清单: %s", ", ".join(all_sources) or "(无)")
                failure = result(written, failed=True, deleted_sources=deleted_sources)
                error = ServiceUnavailableError()
                error.ingest_result = failure  # type: ignore[attr-defined]
                error.deleted_sources = failure.deleted_sources  # type: ignore[attr-defined]
                raise error from None

        # 5) BM25 缓存失效，下次 search 重建
        self._invalidate_bm25()

        # 6) 入库后一致性校验（修复 6）：按来源核对库内实际行数
        mismatch = self._verify_consistency(documents, chunks)
        return result(written, deleted_sources=deleted_sources, mismatch=mismatch)

    def _verify_consistency(
        self, documents: Sequence[PdfDocument], chunks: Sequence[DocumentChunk]
    ) -> bool:
        """按来源核对库内实际行数与期望 chunk 数（修复 6）。

        不一致时逐来源写 error 日志（来源 / 期望 / 实际）并返回 True；
        查询本身失败也视为不一致，交由 ``scripts/ingest.py`` 以非 0 退出码结束。
        """
        expected: dict[str, int] = {}
        for chunk in chunks:
            expected[chunk.source_name] = expected.get(chunk.source_name, 0) + 1
        for doc in documents:
            expected.setdefault(doc.source_name, 0)

        mismatch = False
        try:
            for source in sorted(expected):
                actual = int(self._store.count_by_source(source))
                want = expected[source]
                if actual != want:
                    mismatch = True
                    logger.error(
                        "入库一致性校验失败: 来源=%s 期望=%s 实际=%s",
                        source,
                        want,
                        actual,
                    )
        except Exception as exc:
            logger.error("入库一致性校验无法完成: %s", type(exc).__name__)
            mismatch = True
        return mismatch

    def _invalidate_bm25(self) -> None:
        with self._bm25_lock:
            self._bm25 = None
            self._bm25_ids = []
            self._bm25_rows = {}

    # ---------------- BM25 索引（应用层） ----------------

    def _ensure_bm25(self) -> None:
        if self._bm25 is not None:
            return
        with self._bm25_lock:
            # 双检锁：预热线程与首问并发时只构建一份（构建约 2s）
            if self._bm25 is not None:
                return
            self.bm25_rebuilds += 1  # 供单测/运维观测实际重建次数（修复 3）
            rows = self._store.fetch_all(["id", "content", "source_name", "page", "chunk_id"])
            self._bm25_rows = {str(r["id"]): dict(r) for r in rows if r.get("id")}
            corpus = [tokenize(str(r.get("content") or "")) for r in rows]
            if corpus and any(corpus):
                # BM25Plus：idf = ln(1 + (N-df+0.5)/(df+0.5)) 恒为正，
                # 避免 BM25Okapi 在小语料 / 高频词上 idf<=0 导致稀疏侧整体失效。
                from rank_bm25 import BM25Plus

                self._bm25 = BM25Plus(corpus)
                self._bm25_ids = [str(r["id"]) for r in rows]
            else:
                self._bm25 = None
                self._bm25_ids = []

    # ---------------- 检索（S3-3，DocumentRetrievalPort） ----------------

    def search(self, question: str, top_k: int = 5) -> list[Evidence]:
        """稠密 + BM25 → RRF 融合；返回可追溯依据列表。"""
        # 修复 3：跨进程刷新 —— 独立进程灌文献后，本进程 BM25 与 kb_version
        # 必须在下一次检索前对齐到 manifest 当前值（节流、失败不影响检索）。
        self._ensure_bm25_fresh()
        query = (question or "").strip()
        if not query:
            return []
        limit = max(1, int(top_k))
        candidate_k = max(limit * self._candidate_factor, 20)

        # 稠密侧
        try:
            vector = self._embeddings.embed_query(query)
            # P1：源头超时——Milvus 卡住时最多等 milvus_search_timeout_seconds，
            # 不再把整条问答拖到接口 30s 超时。
            dense_hits = self._store.search(
                vector,
                candidate_k,
                timeout=self._settings.milvus_search_timeout_seconds,
            )
        except ServiceUnavailableError:
            raise
        except Exception as exc:
            logger.warning("文献稠密检索失败: %s", type(exc).__name__)
            raise ServiceUnavailableError() from None
        dense_rows = {str(h["id"]): dict(h) for h in dense_hits if h.get("id")}
        dense_ranking = [str(h["id"]) for h in dense_hits if h.get("id")]

        # BM25 侧（失败降级为纯稠密）
        bm25_ranking: list[str] = []
        try:
            self._ensure_bm25()
            if self._bm25 is not None and self._bm25_ids:
                tokens = tokenize(query)
                scores = [float(s) for s in self._bm25.get_scores(tokens)]
                # 仅当分数有区分度（查询词确实命中语料）时纳入 BM25 排名，
                # 避免无关查询把全量文档以常数分灌入 RRF。
                if tokens and scores and max(scores) > min(scores) + 1e-9:
                    order = sorted(
                        range(len(scores)), key=lambda i: scores[i], reverse=True
                    )
                    bm25_ranking = [self._bm25_ids[i] for i in order][:candidate_k]
        except ServiceUnavailableError:
            logger.warning("BM25 索引不可用，降级为纯稠密检索")
            self._bm25 = None
            self._bm25_ids = []
        except Exception as exc:
            logger.warning("BM25 检索失败，降级为纯稠密检索: %s", type(exc).__name__)
            self._bm25 = None
            self._bm25_ids = []

        fused = rrf_fuse([dense_ranking, bm25_ranking], self._rrf_k)
        if not fused:
            return []
        ranked_ids = sorted(fused, key=lambda cid: fused[cid], reverse=True)[:limit]

        dense_rank = {cid: i + 1 for i, cid in enumerate(dense_ranking)}
        bm25_rank = {cid: i + 1 for i, cid in enumerate(bm25_ranking)}
        evidences: list[Evidence] = []
        for cid in ranked_ids:
            row: Mapping[str, Any] = (
                self._bm25_rows.get(cid) or dense_rows.get(cid) or {}
            )
            content = str(row.get("content") or "").strip()
            if not content:
                continue
            page = int(row.get("page") or 0)
            chunk_id = int(row.get("chunk_id") or 0)
            evidences.append(
                Evidence(
                    content=content,
                    source_type=SourceType.MEDICAL_DOCUMENT,
                    source_name=str(row.get("source_name") or ""),
                    locator=f"第{page}页/块{chunk_id}",
                    score=float(fused[cid]),
                    metadata={
                        "chunk_pk": cid,
                        "page": page,
                        "chunk_id": chunk_id,
                        "dense_rank": dense_rank.get(cid, 0),
                        "bm25_rank": bm25_rank.get(cid, 0),
                        "rrf_score": float(fused[cid]),
                        # 修复 3：用刷新后的 kb_version（经 _ensure_bm25_fresh 对齐 manifest）
                        "kb_version": self.kb_version,
                    },
                )
            )
        return evidences

    def ping(self) -> bool:
        """健康检查：存储与向量模型都可用才为 True（FR-030）。"""
        try:
            return bool(self._store.ping() and self._embeddings.ping())
        except Exception as exc:
            logger.warning("文献库 ping 失败: %s", type(exc).__name__)
            return False

    def close(self) -> None:
        self._store.close()


__all__ = ["DocumentStore", "IngestResult", "rrf_fuse", "tokenize"]

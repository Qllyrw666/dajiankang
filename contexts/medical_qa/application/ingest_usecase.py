"""S3 入库用例（application 层）：解析 → 向量化 / 入库 → 库状态反查 → 写 manifest。

抽取目的（方案 A）：让 **在线服务**（管理后台的预检 / 入库 / 重建）与 **CLI**
（``scripts/ingest.py``）共用同一段编排，消除「CLI 自建一套实例、后台再建一套」
的重复；``scripts.ingest.run()`` 退化为薄封装（构造适配器 → 调本用例）。

三模式（唯一真源，语义不得漂移）：

===============  ==========================================================
模式             行为
===============  ==========================================================
``parse_only``   只解析 + 切分 + sha256 + 判重 + 计数；**不加载 BGE-M3、不碰 Milvus**，
                 因此不需要 :class:`IngestPort`
``dry_run``      解析 + 全量向量化 + 条数校验；**不删不插**、不写 manifest（高成本）
``ingest``       全流程：解析 → 向量化 → 删除 → 分批插入 → 库状态反查 → 写 manifest
===============  ==========================================================

分层约束：本模块**不 import 任何 infrastructure 具体实现**，也不 import ``scripts``；
解析器、在线文献库、manifest 读写全部以端口注入（:class:`PdfLoaderPort` /
:class:`IngestPort` / :class:`ManifestPort`）。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence

from config.logging_config import get_logger

logger = get_logger(__name__)

__all__ = [
    "IngestConsistencyError",
    "IngestMode",
    "IngestOutcome",
    "IngestPlan",
    "IngestPort",
    "ManifestPort",
    "PdfLoaderPort",
    "plan_files",
    "run_ingest",
    "sha256_file",
]

#: 反查库状态时取回的字段（与既有 CLI 口径一致）。
_STORE_STATE_FIELDS: tuple[str, ...] = ("source_name", "chunk_id")
#: 反查上限下限：随库内真实行数放宽，避免默认上限静默截断。
_STORE_STATE_MIN_LIMIT = 10_000


class IngestConsistencyError(RuntimeError):
    """入库后一致性校验未通过；**不写 manifest**，由调用方以非 0 退出码 / 失败任务结束。"""


class IngestMode(str, Enum):
    """入库用例的三种模式。"""

    PARSE_ONLY = "parse_only"
    DRY_RUN = "dry_run"
    INGEST = "ingest"


class PdfLoaderPort(Protocol):
    """PDF → 带来源 / 页码的文本块（解析 + 切分）。"""

    def load_paths(self, paths: Sequence[Path]) -> Sequence[Any]: ...


class IngestPort(Protocol):
    """在线文献库端口：向量化 + 删插 + 库状态反查 + 释放。

    ``ingest`` 的返回值需具备 ``chunks`` / ``mismatch`` 属性（既有 ``IngestResult`` 即可）。
    """

    def ingest(self, documents: Sequence[Any], *, dry_run: bool = False) -> Any: ...

    def count(self) -> int: ...

    def fetch_all(
        self, output_fields: Sequence[str] | None = None, *, limit: int = 10_000
    ) -> list[dict]: ...

    def close(self) -> None: ...


class ManifestPort(Protocol):
    """manifest 组装 / 原子写 / 库状态聚合（infrastructure 的 kb_manifest 即可）。"""

    def build(self, **kwargs: Any) -> dict[str, Any]: ...

    def write(self, manifest: dict[str, Any], path: Path) -> None: ...

    def aggregate_store_state(self, rows: Sequence[Mapping[str, Any]]) -> dict[str, int]: ...


@dataclass(frozen=True)
class IngestPlan:
    """选文件 + 按内容去重 + sha256 的结果（调用方负责，便于 monkeypatch）。"""

    files: tuple[Path, ...]
    duplicates: tuple[str, ...]
    hashes: dict[str, str]


@dataclass(frozen=True)
class IngestOutcome:
    """一次用例执行的结果摘要。"""

    mode: IngestMode
    files: tuple[Path, ...]
    duplicates: tuple[str, ...]
    hashes: dict[str, str]
    #: 解析结果（parse_only 也保留，供预检展示空文本 / 计数）。
    documents: tuple[Any, ...]
    #: 解析出的文档数 / chunk 数（未入库也有值）。
    document_count: int
    parsed_chunks: int
    #: 无文本层（扫描件 / 空页）的来源名。
    empty_text_sources: tuple[str, ...]
    #: 实际写入库内的 chunk 数（parse_only / dry_run 为 0）。
    written_chunks: int = 0
    #: 仅 ingest 模式产出；其余模式为 None（不写 manifest）。
    manifest: dict[str, Any] | None = None
    #: 入库后按来源核对行数是否不一致（仅 ingest 模式有意义）。
    mismatch: bool = False


def sha256_file(path: Path) -> str:
    """文件内容的 SHA256（用于内容去重与清单哈希）。"""
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def plan_files(paths: Sequence[Path], *, hasher: Any = sha256_file) -> IngestPlan:
    """按内容 SHA256 去重并产出 :class:`IngestPlan`（供在线调用方使用）。

    ``scripts.ingest`` 保留自己的 ``select_files`` / ``dedupe_by_content``（既有测试
    对它们做 monkeypatch），因此 CLI 路径**不**经过本函数。
    """
    kept: list[Path] = []
    hashes: dict[str, str] = {}
    duplicates: list[str] = []
    seen: set[str] = set()
    for path in paths:
        digest = str(hasher(path))
        if digest in seen:
            duplicates.append(Path(path).name)
            continue
        seen.add(digest)
        kept.append(Path(path))
        hashes[Path(path).name] = digest
    return IngestPlan(files=tuple(kept), duplicates=tuple(duplicates), hashes=hashes)


def _parsed_chunks(documents: Sequence[Any]) -> int:
    total = 0
    for doc in documents:
        count = getattr(doc, "chunk_count", None)
        if count is None:
            count = len(getattr(doc, "chunks", ()) or ())
        total += int(count)
    return total


def _empty_text_sources(documents: Sequence[Any]) -> tuple[str, ...]:
    return tuple(
        str(getattr(doc, "source_name", ""))
        for doc in documents
        if not bool(getattr(doc, "has_text", True))
    )


def _read_store_state(port: IngestPort, manifest_port: ManifestPort) -> dict[str, int]:
    """入库后从库反查当前状态；失败 / 不完整一律抛 IngestConsistencyError（不写 manifest）。"""
    try:
        total_rows = int(port.count())
        rows = port.fetch_all(
            list(_STORE_STATE_FIELDS),
            limit=max(_STORE_STATE_MIN_LIMIT, total_rows + 1),
        )
        state = manifest_port.aggregate_store_state(rows)
    except Exception as exc:  # 读取失败不泄露内部异常文本
        logger.error("入库后库状态读取失败: %s", type(exc).__name__)
        raise IngestConsistencyError(
            "入库后库状态读取失败，manifest 未更新；请检查文献库后重试。"
        ) from None
    aggregated = sum(state.values())
    if aggregated != total_rows:
        logger.error("入库后库状态不完整: 库内行数=%s 反查聚合=%s", total_rows, aggregated)
        raise IngestConsistencyError(
            "入库后库状态读取不完整，manifest 未更新；请检查文献库后重试。"
        )
    return state


def run_ingest(
    *,
    plan: IngestPlan,
    loader: PdfLoaderPort,
    mode: IngestMode = IngestMode.INGEST,
    ingest_port: IngestPort | None = None,
    manifest_port: ManifestPort | None = None,
    manifest_path: Path | None = None,
    settings: Any = None,
    close_port: bool = False,
) -> IngestOutcome:
    """执行一次入库用例；``ingest`` 模式返回的 :attr:`IngestOutcome.manifest` 即 manifest。

    - ``parse_only``：不需要 ``ingest_port`` / ``manifest_port``，不触碰向量模型与向量库；
    - ``dry_run`` / ``ingest``：必须提供 ``ingest_port``；
    - ``ingest``：还必须提供 ``manifest_port`` / ``manifest_path`` / ``settings``；
    - ``close_port=True`` 时在 finally 中释放端口（CLI 自建实例时为 True）。
    """
    if mode is not IngestMode.PARSE_ONLY and ingest_port is None:
        raise ValueError(f"{mode.value} 模式必须提供 ingest_port")
    if mode is IngestMode.INGEST and (
        manifest_port is None or manifest_path is None or settings is None
    ):
        raise ValueError("ingest 模式必须提供 manifest_port / manifest_path / settings")

    documents = list(loader.load_paths(list(plan.files)))
    parsed = _parsed_chunks(documents)
    empty_sources = _empty_text_sources(documents)

    def outcome(**kwargs: Any) -> IngestOutcome:
        return IngestOutcome(
            mode=mode,
            files=tuple(plan.files),
            duplicates=tuple(plan.duplicates),
            hashes=dict(plan.hashes),
            documents=tuple(documents),
            document_count=len(documents),
            parsed_chunks=parsed,
            empty_text_sources=empty_sources,
            **kwargs,
        )

    if mode is IngestMode.PARSE_ONLY:
        return outcome()

    result: Any = None
    store_state: dict[str, int] = {}
    try:
        if mode is IngestMode.DRY_RUN:
            result = ingest_port.ingest(documents, dry_run=True)  # type: ignore[union-attr]
        else:
            # 兼容既有替身：ingest 模式不传 dry_run 关键字。
            result = ingest_port.ingest(documents)  # type: ignore[union-attr]
        if mode is IngestMode.INGEST and not bool(getattr(result, "mismatch", False)):
            store_state = _read_store_state(ingest_port, manifest_port)  # type: ignore[arg-type]
    finally:
        if close_port:
            ingest_port.close()  # type: ignore[union-attr]

    if mode is IngestMode.DRY_RUN:
        return outcome()

    if bool(getattr(result, "mismatch", False)):
        raise IngestConsistencyError(
            "入库一致性校验未通过，manifest 未更新；请检查文献库后重试。"
        )

    now = datetime.now()
    manifest = manifest_port.build(  # type: ignore[union-attr]
        files=list(plan.files),
        hashes=dict(plan.hashes),
        documents=documents,
        chunk_count=int(getattr(result, "chunks", 0)),
        batch_id=now.strftime("%Y%m%d-%H%M%S"),
        created_at=now.isoformat(timespec="seconds"),
        settings=settings,
        duplicates_skipped=list(plan.duplicates),
        store_state=store_state,
    )
    manifest_port.write(manifest, manifest_path)  # type: ignore[union-attr]
    return outcome(
        written_chunks=int(getattr(result, "chunks", 0)),
        manifest=manifest,
    )

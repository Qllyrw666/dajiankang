"""知识库版本标识（manifest）读写与计算（S3 / 修复 7）。

从 ``scripts/ingest.py`` 下沉到 infrastructure 层，使 **application / domain 无需
依赖 scripts**，且 S6 服务端可在运行时独立读取 ``kb_version``（修复 3 的跨进程
刷新依赖此模块）。

职责：
- ``load_manifest`` / ``write_manifest``：manifest 文件读写（写操作保持原子替换）；
- ``compute_content_hash``：只哈希「文件名:内容 SHA256」文档清单（语义不变）；
- ``kb_version_inputs`` / ``compute_kb_version``：知识库版本 = 清单 + 5 个参数（修复 2）；
- ``build_manifest``：组装 manifest 字典（纯函数）。

分层：本模块允许依赖 ``config``（配置）与同层 ``pdf_loader`` 的类型，
**不得反向依赖 ``scripts``**（由分层守护测试保证）。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from config.settings import PROJECT_ROOT, Settings, get_settings
from contexts.medical_qa.infrastructure.pdf_loader import PdfDocument

MANIFEST_VERSION = 1

#: 默认 manifest 路径；S6 服务端与 CLI 共用。
DEFAULT_MANIFEST_PATH = PROJECT_ROOT / "config" / "manifest.json"


def compute_content_hash(hashes: dict[str, str]) -> str:
    """文档清单哈希：文件名 + 内容 SHA256 排序拼接后再 SHA256。

    **语义不变**（修复 2）：只哈希文档清单，不含切分/模型/集合参数；
    manifest 的 ``content_sha256`` 字段继续使用该值。
    """
    payload = "\n".join(f"{name}:{digest}" for name, digest in sorted(hashes.items()))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def kb_version_inputs(settings: Settings | None = None) -> dict[str, Any]:
    """参与 ``kb_version`` 哈希的 5 个参数（修复 2）。

    ``embedding_model`` 只取目录名 ``Path(...).name``，**不得带盘符**：
    同一模型在不同机器/盘符下应得到相同的知识库版本。
    """
    cfg = settings or get_settings()
    return {
        "manifest_version": MANIFEST_VERSION,
        "collection": cfg.milvus_collection,
        "embedding_model": Path(cfg.embedding_model_path).name,
        "chunk_size": int(cfg.chunk_size),
        "chunk_overlap": int(cfg.chunk_overlap),
    }


def compute_kb_version(
    hashes: dict[str, str],
    inputs: dict[str, Any] | None = None,
    *,
    settings: Settings | None = None,
) -> str:
    """知识库版本（修复 2）：文档清单 + 5 个参数共同决定，取 sha256 前 16 位。

    payload 固定顺序、``\\n`` 分隔：
    ``manifest_version`` / ``collection`` / ``embedding_model 目录名`` /
    ``chunk_size`` / ``chunk_overlap`` / 排序后的 ``文件名:内容SHA256`` 清单。
    """
    parts = inputs if inputs is not None else kb_version_inputs(settings)
    lines = [
        str(parts["manifest_version"]),
        str(parts["collection"]),
        str(Path(str(parts["embedding_model"])).name),
        str(parts["chunk_size"]),
        str(parts["chunk_overlap"]),
    ]
    lines.extend(f"{name}:{digest}" for name, digest in sorted(hashes.items()))
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:16]


def aggregate_store_state(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """把 ``fetch_all(["source_name", "chunk_id"])`` 的行按来源聚合为 chunk 数（修复 5）。

    纯函数，便于单测；空行 / 空来源忽略。
    """
    state: dict[str, int] = {}
    for row in rows:
        name = str(row.get("source_name") or "")
        if name:
            state[name] = state.get(name, 0) + 1
    return state


def build_manifest(
    *,
    files: Sequence[Path],
    hashes: dict[str, str],
    documents: Sequence[PdfDocument],
    chunk_count: int,
    batch_id: str,
    created_at: str,
    settings: Settings,
    duplicates_skipped: Sequence[str] = (),
    store_state: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """组装 manifest（纯函数，便于单测）。

    修复 5 —— manifest 描述**库当前状态**而非本次入参：
    - ``store_state`` 为入库后从库反查并聚合的 ``{来源: 实际 chunk 数}``；
      传入时 ``document_count`` / ``chunk_count`` / ``store_document_count`` /
      ``store_chunk_count`` 全部取**库内实际值**，``documents[]`` 也以库内实际
      存在的来源为准，0 块的来源（本次入参中无文本层、库内无记录）同样出现，
      标 ``has_text=false, chunks=0``；
    - ``store_state is None``（既有纯函数单测未传）时退化为本次入参语义：
      ``store_state`` 由 ``documents`` 推导，行为与旧版一致，不破坏既有测试。
    - ``batch_id`` / ``created_at`` 始终表示**最近一次入库批次**。
    """
    content_hash = compute_content_hash(hashes)
    version_inputs = kb_version_inputs(settings)
    kb_version = compute_kb_version(hashes, version_inputs)

    by_name = {d.source_name: d for d in documents}
    file_by_name = {path.name: path for path in files}

    if store_state is None:
        # 向后兼容：老调用点未反查库时，用本次解析结果作为库状态
        effective_state: dict[str, int] = {
            d.source_name: d.chunk_count for d in documents
        }
        store_document_count = len(files)
        store_chunk_count = int(chunk_count)
        doc_names: list[str] = [p.name for p in files]
    else:
        effective_state = {str(k): int(v) for k, v in store_state.items()}
        store_document_count = len(effective_state)
        store_chunk_count = sum(effective_state.values())
        # 以库内实际来源为准，且 0 块来源（本次解析到但库内无记录）也要出现。
        # 顺序：本次入参来源优先（保持既有调用对 documents[0] 的假设），
        # 其余库内历史来源按名补齐（sorted 保证确定性）。
        zero_text_sources = {d.source_name for d in documents if not d.has_text}
        universe = set(effective_state) | zero_text_sources
        ordered = [p.name for p in files if p.name in universe]
        ordered.extend(sorted(universe - set(ordered)))
        doc_names = ordered

    doc_entries: list[dict[str, Any]] = []
    for name in doc_names:
        path = file_by_name.get(name)
        doc = by_name.get(name)
        chunks = effective_state.get(name, 0)
        doc_entries.append(
            {
                "file": name,
                "sha256": hashes.get(name, ""),
                "size_bytes": path.stat().st_size if path and path.is_file() else 0,
                "pages": doc.page_count if doc else 0,
                "chunks": chunks,
                "has_text": chunks > 0,
            }
        )

    return {
        "manifest_version": MANIFEST_VERSION,
        "kb_version": kb_version,
        "content_sha256": content_hash,
        "kb_version_inputs": version_inputs,
        "batch_id": batch_id,
        "created_at": created_at,
        "collection": settings.milvus_collection,
        "embedding_model": str(settings.embedding_model_path),
        "chunk_size": settings.chunk_size,
        "chunk_overlap": settings.chunk_overlap,
        "retrieval": {
            "dense": "bge-m3",
            "sparse": "bm25(app-layer)",
            "fusion": "rrf",
            "rrf_k": settings.rrf_k,
            "top_k": settings.retrieval_top_k,
        },
        # 修复 5：document_count / chunk_count 改为「库内实际值」
        # （由 documents[] 聚合，与下面直接反查的 store_* 交叉校验；
        #   0 块来源 chunks=0，故两者通常相等，不再等于本次入参数）
        "document_count": len(doc_entries),
        "chunk_count": sum(e["chunks"] for e in doc_entries),
        "store_document_count": store_document_count,
        "store_chunk_count": store_chunk_count,
        "duplicates_skipped": list(duplicates_skipped),
        "documents": doc_entries,
    }


def write_manifest(manifest: dict[str, Any], path: Path) -> None:
    """原子写入 manifest.json（先写临时文件再替换）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load_manifest(path: Path | None = None) -> dict[str, Any]:
    """读取当前知识库版本标识；S5 缓存 key / S6 刷新用 ``kb_version`` 字段。

    文件不存在或读取失败一律返回 ``{}``，绝不向上抛异常。
    """
    target = path or DEFAULT_MANIFEST_PATH
    try:
        if not target.is_file():
            return {}
        return json.loads(target.read_text(encoding="utf-8"))
    except Exception:  # 缺失/损坏/权限问题都视为「无 manifest」
        return {}


__all__ = [
    "MANIFEST_VERSION",
    "DEFAULT_MANIFEST_PATH",
    "compute_content_hash",
    "kb_version_inputs",
    "compute_kb_version",
    "build_manifest",
    "aggregate_store_state",
    "write_manifest",
    "load_manifest",
]

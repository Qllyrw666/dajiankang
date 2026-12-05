"""资料管理适配器（A3）：文件系统 + manifest + 文献库计数 + 登记表。

分层约束：本模块**不得** import ``contexts.medical_qa.*``（含 infrastructure），
因此：
- sha256 在本地实现（8 行）；
- 文献库只通过构造注入的 ``store_provider()`` 使用（由组合根注入在线实例）。

安全规则（ACC-ADM-21）：
- 只接受 ``documents_root`` 之下的路径；``resolve()`` 后做前缀比对，
  ``..`` / 符号链接 / 绝对路径绕行一律拒绝；
- 只接受 ``.pdf``；单文件 ≤ ``max_document_mb``；
- 登记只做 stat + sha256，不解析、不入库。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Mapping

from contexts.ops_console.domain.clock import now_iso
from contexts.ops_console.domain.errors import NotFoundError, ValidationError

__all__ = ["DocumentAdminAdapter"]

_MAX_DEFAULT_MB = 50


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class DocumentAdminAdapter:
    """资料清单 / 路径登记 / 库内计数 / 登记表持久化。"""

    def __init__(
        self,
        *,
        settings: Any,
        store_provider: Callable[[], Any | None],
        registry_path: Path | None = None,
        manifest_path: Path | None = None,
    ) -> None:
        self._settings = settings
        self._store_provider = store_provider
        root = Path(getattr(settings, "documents_root", "runtime/documents"))
        self._root = root.resolve()
        self._data_dir = Path(getattr(settings, "data_dir", "data")).resolve()
        self._manifest_path = Path(manifest_path or "config/manifest.json")
        self._registry_path = Path(registry_path or (self._root.parent / "documents_registry.json"))
        self._max_bytes = int(getattr(settings, "max_document_mb", _MAX_DEFAULT_MB)) * 1024 * 1024

    # ------------------------------------------------------------------ 基础

    @property
    def root(self) -> Path:
        return self._root

    def read_manifest(self) -> dict[str, Any]:
        try:
            return json.loads(self._manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _registry(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self._registry_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_registry(self, data: Mapping[str, Any]) -> None:
        self._registry_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._registry_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self._registry_path)

    # ------------------------------------------------------------------ 路径安全

    def safe_path(self, raw_path: str) -> Path:
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValidationError("路径不能为空。")
        candidate = Path(raw_path.strip())
        if not candidate.is_absolute():
            candidate = self._root / candidate
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            raise NotFoundError("文件不存在或不可访问。") from None
        if resolved != self._root and self._root not in resolved.parents:
            raise ValidationError("只允许登记 documents_root 目录下的文件。")
        if resolved.suffix.lower() != ".pdf":
            raise ValidationError("只支持 PDF 文件。")
        if not resolved.is_file():
            raise NotFoundError("路径不是文件。")
        if resolved.stat().st_size > self._max_bytes:
            raise ValidationError(f"文件超过 {self._max_bytes // (1024 * 1024)}MB 限制。")
        return resolved

    # ------------------------------------------------------------------ 登记

    def register(self, raw_path: str) -> dict[str, Any]:
        path = self.safe_path(raw_path)
        digest = _sha256_file(path)
        doc_id = digest[:12]
        size = path.stat().st_size

        manifest = self.read_manifest()
        known: dict[str, str] = {
            str(item.get("sha256")): str(item.get("file")) for item in manifest.get("documents") or []
        }
        registry = self._registry()
        duplicate_of = known.get(digest)
        for item in registry.values():
            if str(item.get("sha256")) == digest:
                duplicate_of = duplicate_of or str(item.get("file"))
        if digest not in registry and duplicate_of is None:
            registry[doc_id] = {
                "doc_id": doc_id,
                "path": str(path),
                "file": path.name,
                "sha256": digest,
                "size_bytes": size,
                "registered_at": now_iso(),
                "pages": 0,
                "chunks": 0,
                "has_text": True,
                "applied": False,
            }
            self._save_registry(registry)
        return {
            "doc_id": doc_id,
            "file": path.name,
            "sha256": digest,
            "size_bytes": size,
            "duplicate": duplicate_of is not None,
            "duplicate_of": duplicate_of,
        }

    def update_registry_after_parse(self, doc_id: str, *, pages: int, chunks: int, has_text: bool) -> None:
        registry = self._registry()
        item = registry.get(doc_id)
        if item is None:
            return
        item.update({"pages": int(pages), "chunks": int(chunks), "has_text": bool(has_text)})
        self._save_registry(registry)

    def mark_applied(self, doc_id: str) -> None:
        registry = self._registry()
        item = registry.get(doc_id)
        if item is None:
            return
        item["applied"] = True
        item["applied_at"] = now_iso()
        self._save_registry(registry)

    # ------------------------------------------------------------------ 解析

    def resolve_doc_id(self, doc_id: str) -> Path:
        if not isinstance(doc_id, str) or len(doc_id) < 8 or not all(
            char in "0123456789abcdef" for char in doc_id.lower()
        ):
            raise ValidationError("doc_id 非法。")
        entry = self._registry().get(doc_id)
        if entry is not None:
            return self.safe_path(str(entry.get("path")))
        for item in self.read_manifest().get("documents") or []:
            if str(item.get("sha256", "")).startswith(doc_id):
                for base in (self._root, self._data_dir):
                    candidate = base / str(item.get("file"))
                    if candidate.is_file():
                        return candidate.resolve()
        raise NotFoundError("未找到对应文档（可能尚未登记）。")

    # ------------------------------------------------------------------ 清单

    def _store_counts(self) -> dict[str, int] | None:
        store = self._store_provider()
        if store is None:
            return None
        try:
            total = int(store.count())
            rows = store.fetch_all(["source_name"], limit=max(1, total + 1))
        except Exception:
            return None
        counts: dict[str, int] = {}
        for row in rows:
            if isinstance(row, Mapping):
                name = str(row.get("source_name") or "")
            else:  # pragma: no cover - 某些适配器返回对象
                name = str(getattr(row, "source_name", ""))
            if name:
                counts[name] = counts.get(name, 0) + 1
        return counts

    def list_documents(self) -> dict[str, Any]:
        manifest = self.read_manifest()
        manifest_docs = list(manifest.get("documents") or [])
        counts = self._store_counts()
        seen: set[str] = set()
        documents: list[dict[str, Any]] = []

        for item in manifest_docs:
            digest = str(item.get("sha256") or "")
            doc_id = digest[:12]
            name = str(item.get("file") or "")
            chunks = int(item.get("chunks") or 0)
            in_store = bool(counts is not None and counts.get(name, 0) > 0)
            seen.add(doc_id)
            documents.append(
                {
                    "doc_id": doc_id,
                    "file": name,
                    "sha256": digest,
                    "size_bytes": int(item.get("size_bytes") or 0),
                    "pages": int(item.get("pages") or 0),
                    "chunks": chunks,
                    "has_text": bool(item.get("has_text", True)),
                    "in_manifest": True,
                    "in_store": in_store,
                    "consistent": bool(
                        counts is None
                        or counts.get(name, 0) == chunks
                    ),
                    "archived_candidate": False,
                }
            )

        for doc_id, item in self._registry().items():
            if doc_id in seen:
                continue
            documents.append(
                {
                    "doc_id": doc_id,
                    "file": str(item.get("file") or ""),
                    "sha256": str(item.get("sha256") or ""),
                    "size_bytes": int(item.get("size_bytes") or 0),
                    "pages": int(item.get("pages") or 0),
                    "chunks": int(item.get("chunks") or 0),
                    "has_text": bool(item.get("has_text", True)),
                    "in_manifest": False,
                    "in_store": False,
                    "consistent": True,
                    "archived_candidate": not bool(item.get("applied")),
                }
            )

        store_docs = len(counts) if counts is not None else 0
        store_chunks = sum(counts.values()) if counts is not None else 0
        return {
            "documents": documents,
            "manifest_document_count": len(manifest_docs),
            "store_document_count": store_docs,
            "store_chunk_count": store_chunks,
            "consistent": bool(
                counts is None
                or (
                    store_docs == int(manifest.get("store_document_count") or store_docs)
                    and store_chunks == int(manifest.get("store_chunk_count") or store_chunks)
                )
            ),
            "archived_candidates": [doc["file"] for doc in documents if doc["archived_candidate"]],
        }

    def archive_candidates(self) -> dict[str, Any]:
        data = self.list_documents()
        candidates = [item["file"] for item in data["documents"] if item["archived_candidate"]]
        return {
            "registered": candidates,
            "note": "仅登记待删清单，不删除任何文件；删除需人工执行 CLI 并备份文献库。",
        }

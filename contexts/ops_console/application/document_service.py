"""A3 资料用例：登记 / 预检（parse_only）/ 入库任务 / 重建索引 / chunk 抽样 / 待删清单。

冻结约束：
- 预检固定 ``parse_only``：只解析 + 切分 + sha256 + 判重 + 计数，**不加载 BGE-M3、不碰 Milvus**；
- ``ingest`` 必须先预检拿 ``confirm_token``，且令牌绑定 ``doc_ids + mode + operator``；
- 入库任务：检查点顺序 ``parsed → inserting（破坏性，此后取消 409） → 完成``；
- 互斥：先取 ``ingest.lock``，再置维护门禁，``finally`` 逆序释放；
- 入库必须使用**在线** ``DocumentStore`` 实例（由组合根注入），本层不构造任何适配器。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from contexts.medical_qa.application.ingest_usecase import IngestMode, plan_files, run_ingest
from contexts.ops_console.domain.enums import TaskType
from contexts.ops_console.domain.errors import ValidationError
from contexts.ops_console.domain.models import AuditEntry

__all__ = ["DocumentService"]


def _summary(outcome: Any) -> dict[str, Any]:
    return {
        "mode": getattr(outcome, "mode").value if getattr(outcome, "mode", None) else "",
        "document_count": int(getattr(outcome, "document_count", 0)),
        "parsed_chunks": int(getattr(outcome, "parsed_chunks", 0)),
        "written_chunks": int(getattr(outcome, "written_chunks", 0)),
        "duplicates": list(getattr(outcome, "duplicates", ())),
        "empty_text": list(getattr(outcome, "empty_text_sources", ())),
        "mismatch": bool(getattr(outcome, "mismatch", False)),
    }


class DocumentService:
    """资料与入库用例。"""

    def __init__(
        self,
        *,
        settings: Any,
        admin: Any,
        loader: Any,
        ingest_port_provider: Callable[[], Any],
        manifest_port: Any,
        manifest_path: Path,
        lock: Any,
        maintenance: Any,
        tasks: Any,
        confirm: Any,
        audit: Any,
    ) -> None:
        self._settings = settings
        self._manifest_path = Path(manifest_path)
        self._admin = admin
        self._loader = loader
        self._port_provider = ingest_port_provider
        self._manifest = manifest_port
        self._lock = lock
        self._maintenance = maintenance
        self._tasks = tasks
        self._confirm = confirm
        self._audit = audit

    # ------------------------------------------------------------------ 只读

    def documents(self) -> dict[str, Any]:
        return self._admin.list_documents()

    def archive_candidates(self) -> dict[str, Any]:
        return self._admin.archive_candidates()

    def chunks(self, doc_id: str, *, limit: int = 5) -> dict[str, Any]:
        path = self._admin.resolve_doc_id(doc_id)
        documents = list(self._loader.load_paths([Path(path)]))
        rows: list[dict[str, Any]] = []
        total = 0
        for doc in documents:
            for chunk in getattr(doc, "chunks", ()) or ():
                total += 1
                if len(rows) >= max(1, min(limit, 20)):
                    continue
                rows.append(
                    {
                        "chunk_id": int(getattr(chunk, "chunk_id", 0)),
                        "page": int(getattr(chunk, "page", 0)),
                        "content": str(getattr(chunk, "content", ""))[:400],
                    }
                )
        return {"doc_id": doc_id, "chunks": rows, "limit": int(limit), "total": total}

    # ------------------------------------------------------------------ 登记

    def register(self, path: str, *, actor: Mapping[str, Any], request_id: str | None) -> dict[str, Any]:
        result = self._admin.register(path)
        if self._audit is not None:
            self._tasks.uow.run(
                lambda tx: self._audit.record(
                    tx,
                    AuditEntry(
                        action="documents:register",
                        resource="document",
                        auth_method=str(actor.get("auth_method") or "cookie"),
                        actor_id=actor.get("id"),
                        actor_username=actor.get("username"),
                        role=str(actor.get("role") or ""),
                        target=str(result.get("file") or "")[:200],
                        after={"sha256": result.get("sha256"), "duplicate": result.get("duplicate")},
                        reason=None,
                        ip=actor.get("ip"),
                        ua=actor.get("ua"),
                        request_id=request_id,
                    ).to_payload(),
                )
            )
        return result

    # ------------------------------------------------------------------ 预检

    def preflight(self, doc_ids: Sequence[str], mode: str, *, user_id: int | None) -> dict[str, Any]:
        if not doc_ids:
            raise ValidationError("请至少选择一个文档。")
        ingest_mode = IngestMode(str(mode))
        paths = [Path(self._admin.resolve_doc_id(doc_id)) for doc_id in doc_ids]
        plan = plan_files(paths)
        outcome = run_ingest(plan=plan, loader=self._loader, mode=IngestMode.PARSE_ONLY)
        for doc in getattr(outcome, "documents", ()) or ():
            name = str(getattr(doc, "source_name", ""))
            for doc_id, path in zip(doc_ids, paths):
                if Path(path).name == name:
                    self._admin.update_registry_after_parse(
                        doc_id,
                        pages=len(getattr(doc, "pages", ()) or ()),
                        chunks=int(getattr(doc, "chunk_count", 0) or len(getattr(doc, "chunks", ()) or ())),
                        has_text=bool(getattr(doc, "has_text", True)),
                    )
        chunks = int(getattr(outcome, "parsed_chunks", 0))
        token, expires_at = self._confirm.issue(doc_ids=doc_ids, mode=ingest_mode.value, user_id=user_id)
        return {
            "confirm_token": token,
            "expires_at": expires_at,
            "mode": ingest_mode.value,
            "doc_ids": list(doc_ids),
            "document_count": int(getattr(outcome, "document_count", 0)),
            "chunk_count": chunks,
            "duplicates": list(getattr(outcome, "duplicates", ())),
            "empty_text": list(getattr(outcome, "empty_text_sources", ())),
            "estimated_seconds": max(5, int(chunks * 0.6)),
            "high_cost": ingest_mode is not IngestMode.PARSE_ONLY,
        }

    # ------------------------------------------------------------------ 任务

    def ingest(
        self,
        doc_ids: Sequence[str],
        mode: str,
        confirm_token: str,
        *,
        actor: Mapping[str, Any],
        request_id: str | None,
    ) -> dict[str, Any]:
        ingest_mode = IngestMode(str(mode))
        self._confirm.verify(
            confirm_token, doc_ids=doc_ids, mode=ingest_mode.value, user_id=actor.get("id")
        )
        paths = [Path(self._admin.resolve_doc_id(doc_id)) for doc_id in doc_ids]
        plan = plan_files(paths)

        def _run(handle: Any) -> dict[str, Any]:
            handle.checkpoint("parsed")
            handle.progress(10)
            port = self._port_provider()
            if ingest_mode is not IngestMode.PARSE_ONLY and port is None:
                raise ValidationError("文献库尚未就绪（问答服务未装配），请稍后重试。")
            self._lock.acquire()
            self._maintenance.activate(handle.task_id)
            try:
                if ingest_mode is IngestMode.INGEST:
                    # 破坏性阶段：`DocumentStore.ingest` 先删后插，此后取消一律 409
                    handle.destructive_started("inserting")
                else:
                    handle.checkpoint("embedded")
                handle.progress(30)
                outcome = run_ingest(
                    plan=plan,
                    loader=self._loader,
                    mode=ingest_mode,
                    ingest_port=port if ingest_mode is not IngestMode.PARSE_ONLY else None,
                    manifest_port=self._manifest if ingest_mode is IngestMode.INGEST else None,
                    manifest_path=self._manifest_path,
                    settings=self._settings if ingest_mode is IngestMode.INGEST else None,
                )
                for doc_id in doc_ids:
                    self._admin.mark_applied(doc_id)
                handle.progress(95)
                return _summary(outcome)
            finally:
                self._maintenance.deactivate(handle.task_id)
                self._lock.release()

        params = {"doc_ids": list(doc_ids), "mode": ingest_mode.value, "files": [p.name for p in paths]}
        return self._tasks.create(
            task_type=TaskType.INGEST,
            params=params,
            actor=actor,
            request_id=request_id,
            run=_run,
            reason=f"资料入库（{ingest_mode.value}）",
        )

    def reindex(self, *, actor: Mapping[str, Any], request_id: str | None) -> dict[str, Any]:
        def _run(handle: Any) -> dict[str, Any]:
            handle.checkpoint("parsed")
            port = self._port_provider()
            if port is None:
                raise ValidationError("文献库尚未就绪（问答服务未装配），请稍后重试。")
            self._lock.acquire()
            self._maintenance.activate(handle.task_id)
            try:
                handle.destructive_started("manifest")
                reload_fn = getattr(port, "reload", None)
                if callable(reload_fn):
                    reload_fn()
                return {"reloaded": True}
            finally:
                self._maintenance.deactivate(handle.task_id)
                self._lock.release()

        return self._tasks.create(
            task_type=TaskType.REINDEX,
            params={"scope": "all"},
            actor=actor,
            request_id=request_id,
            run=_run,
            reason="重建 BM25 / 实体名称表",
        )

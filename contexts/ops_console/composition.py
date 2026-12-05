"""ops_console 组合根（A1~A6）：唯一装配点。

``mount_ops(app)``：
1. 建运维库（``OpsDatabase``）+ 幂等迁移 + PRAGMA 断言；
2. 装配端口实现与 A1~A6 用例，挂到 ``app.state.ops``；
3. 插入中间件：``RequestId``（最外）→ ``Maintenance`` → ``ErrorCapture`` → ``Identity`` → ``RateLimit``；
4. 挂鉴权路由与 admin 路由，注册 ops 领域错误处理器；
5. 启动前把残留 ``queued/running`` 任务置 ``interrupted``，并按需启动健康采样线程。

约束：ops 侧**禁止**构造 ``MilvusLiteStore`` / ``BgeM3Embeddings`` / ``DocumentStore``；
入库一律复用 ``qa_service.dependencies.documents`` 的在线实例。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from config.logging_config import get_logger
from config.settings import Settings

from contexts.medical_qa.domain.enums import QueryType
from contexts.medical_qa.domain.relations import RELATION_CATALOG
from contexts.medical_qa.domain.value_objects import HealthEntity as HealthEntityVO
from contexts.medical_qa.domain.value_objects import Intent
from contexts.ops_console.application.account_service import AccountService
from contexts.ops_console.application.audit_service import AuditService
from contexts.ops_console.application.auth_service import AuthService
from contexts.ops_console.application.capability_service import CapabilityService
from contexts.ops_console.application.config_service import ConfigService
from contexts.ops_console.application.document_service import DocumentService
from contexts.ops_console.application.error_service import ErrorService
from contexts.ops_console.application.ingest_confirm import ConfirmTokenCodec
from contexts.ops_console.application.knowledge_service import KnowledgeService
from contexts.ops_console.application.observability_service import ObservabilityService
from contexts.ops_console.application.task_service import TaskService
from contexts.ops_console.infrastructure.audit_log import SqliteAuditLog
from contexts.ops_console.infrastructure.config_store import ConfigStore
from contexts.ops_console.infrastructure.document_admin import DocumentAdminAdapter
from contexts.ops_console.infrastructure.health_probe import ServiceHealthProbe
from contexts.ops_console.infrastructure.maintenance import MaintenanceState
from contexts.ops_console.infrastructure.observability_store import ObservabilityStore
from contexts.ops_console.infrastructure.passwords import Pbkdf2PasswordHasher
from contexts.ops_console.infrastructure.sampler import HealthSampler
from contexts.ops_console.infrastructure.session_codec import HmacSessionCodec, resolve_session_secret
from contexts.ops_console.infrastructure.session_store import SqliteSessionStore
from contexts.ops_console.infrastructure.sqlite_db import OpsDatabase
from contexts.ops_console.infrastructure.task_runner import TaskRunner
from contexts.ops_console.infrastructure.task_store import SqliteTaskStore
from contexts.ops_console.infrastructure.token_store import SqliteTokenStore
from contexts.ops_console.infrastructure.unit_of_work import OpsUnitOfWork
from contexts.ops_console.infrastructure.user_directory import SqliteUserDirectory
from contexts.ops_console.interfaces.errors import register_ops_exception_handlers
from contexts.ops_console.interfaces.middleware import (
    ErrorCaptureMiddleware,
    IdentityMiddleware,
    MaintenanceMiddleware,
)
from contexts.ops_console.interfaces.routes import build_admin_router, build_auth_router

logger = get_logger(__name__)

__all__ = ["OpsContext", "build_ops_context", "mount_ops"]


@dataclass
class OpsContext:
    """挂到 ``app.state.ops`` 的装配结果。"""

    db: OpsDatabase
    auth: AuthService
    audit: AuditService
    users: SqliteUserDirectory
    sessions: SqliteSessionStore
    tokens: SqliteTokenStore
    tasks: TaskService
    observability: ObservabilityService
    documents: DocumentService
    knowledge: KnowledgeService
    config: ConfigService
    errors: ErrorService
    capabilities: CapabilityService
    accounts: AccountService
    maintenance: MaintenanceState
    sampler: HealthSampler | None
    runner: TaskRunner
    started_at: float = field(default_factory=time.time)


# --------------------------------------------------------------------------- 适配器


class _IngestLockAdapter:
    """把 ``acquire_ingest_lock`` 的上下文管理器包成 ``acquire()/release()``。"""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._ctx: Any = None

    def acquire(self) -> None:
        from contexts.medical_qa.infrastructure.ingest_lock import acquire_ingest_lock

        ctx = acquire_ingest_lock(self._path)
        ctx.__enter__()
        self._ctx = ctx

    def release(self) -> None:
        if self._ctx is not None:
            try:
                self._ctx.__exit__(None, None, None)
            finally:
                self._ctx = None


class _ManifestAdapter:
    """``kb_manifest`` 的端口化封装（build / write / aggregate）。"""

    def build(self, **kwargs: Any) -> dict[str, Any]:
        from contexts.medical_qa.infrastructure.kb_manifest import build_manifest

        return build_manifest(**kwargs)

    def write(self, manifest: dict[str, Any], path: Path) -> None:
        from contexts.medical_qa.infrastructure.kb_manifest import write_manifest

        write_manifest(manifest, Path(path))

    def aggregate_store_state(self, rows: Any) -> dict[str, int]:
        from contexts.medical_qa.infrastructure.kb_manifest import aggregate_store_state

        return aggregate_store_state(rows)


def _preview_builder(service_provider: Callable[[], Any]) -> Callable[[str, str, int], dict[str, Any]]:
    def _preview(query_type: str, subject: str, limit: int) -> dict[str, Any]:
        service = service_provider()
        deps = getattr(service, "dependencies", None)
        kg = getattr(deps, "kg", None)
        if kg is None:
            return {"rows": [], "truncated": False}
        intent = Intent(query_type=QueryType(query_type), subject=HealthEntityVO(name=subject or ""))
        evidences = list(kg.query(intent, limit=limit) or [])
        rows = [
            {
                "subject": subject,
                "relation": query_type,
                "object": str(getattr(evidence, "content", ""))[:120],
            }
            for evidence in evidences
        ]
        return {"rows": rows, "truncated": len(rows) >= limit}

    return _preview


def _schema_probe(service_provider: Callable[[], Any]) -> Callable[[], dict[str, Any]]:
    cypher = "MATCH (a)-[r]->(b) RETURN type(r) AS rel, labels(a)[0] AS from_label, labels(b)[0] AS to_label, count(*) AS count"

    def _probe() -> dict[str, Any]:
        service = service_provider()
        deps = getattr(service, "dependencies", None)
        kg = getattr(deps, "kg", None)
        client = getattr(kg, "client", None)
        if client is None:
            return {"node_labels": []}
        rows = client.query(cypher) or []
        labels: set[str] = set()
        for row in rows:
            labels.add(str(row.get("from_label") or ""))
            labels.add(str(row.get("to_label") or ""))
        return {"node_labels": sorted(label for label in labels if label)}

    return _probe


def _graph_check(service_provider: Callable[[], Any]) -> Callable[[], dict[str, Any]]:
    def _check() -> dict[str, Any]:
        service = service_provider()
        deps = getattr(service, "dependencies", None)
        kg = getattr(deps, "kg", None)
        client = getattr(kg, "client", None)
        if client is None:
            return {"checked": len(RELATION_CATALOG), "drift": [], "available": False}
        rows = client.query(
            "MATCH (a)-[r]->(b) RETURN type(r) AS rel, labels(a)[0] AS from_label, "
            "labels(b)[0] AS to_label, count(*) AS count"
        ) or []
        present = {str(row.get("rel")) for row in rows}
        drift = [key for key in RELATION_CATALOG if key not in present]
        self_ref = client.query(
            "MATCH (a)-[r:drugs_of]->(b) WHERE a.name = b.name RETURN count(*) AS count"
        ) or []
        return {
            "checked": len(RELATION_CATALOG),
            "present": len(present & set(RELATION_CATALOG)),
            "drift": drift,
            "drugs_of_self_reference": int(self_ref[0].get("count", 0)) if self_ref else 0,
        }

    return _check


# --------------------------------------------------------------------------- 装配


def build_ops_context(
    *,
    settings: Settings,
    db_path: Path | str | None = None,
    service_provider: Callable[[], Any] | None = None,
) -> OpsContext:
    """建库 + 装配端口实现与用例（不挂路由、不挂中间件）。"""
    database = OpsDatabase(db_path if db_path is not None else settings.ops_db_path)
    database.initialize()

    provider = service_provider or (lambda: None)
    uow = OpsUnitOfWork(database)
    users = SqliteUserDirectory(database)
    sessions = SqliteSessionStore(database)
    tokens = SqliteTokenStore(database)
    audit = AuditService(SqliteAuditLog(database))
    auth = AuthService(
        uow=uow,
        users=users,
        sessions=sessions,
        tokens=tokens,
        hasher=Pbkdf2PasswordHasher(),
        codec=HmacSessionCodec(resolve_session_secret(settings)),
        audit=audit,
    )

    maintenance = MaintenanceState()
    runner = TaskRunner()
    task_store = SqliteTaskStore(database)
    tasks = TaskService(store=task_store, uow=uow, runner=runner, audit=audit)

    from contexts.medical_qa.infrastructure.pdf_loader import PdfDocumentLoader

    loader = PdfDocumentLoader(
        chunk_size=int(getattr(settings, "chunk_size", 500) or 500),
        chunk_overlap=int(getattr(settings, "chunk_overlap", 80) or 80),
    )
    manifest_path = Path(__file__).resolve().parents[2] / "config" / "manifest.json"
    admin = DocumentAdminAdapter(
        settings=settings,
        store_provider=lambda: getattr(getattr(provider(), "dependencies", None), "documents", None),
        manifest_path=manifest_path,
    )
    lock = _IngestLockAdapter(Path(settings.ingest_lock_path))
    documents = DocumentService(
        settings=settings,
        admin=admin,
        loader=loader,
        ingest_port_provider=lambda: getattr(getattr(provider(), "dependencies", None), "documents", None),
        manifest_port=_ManifestAdapter(),
        manifest_path=manifest_path,
        lock=lock,
        maintenance=maintenance,
        tasks=tasks,
        confirm=ConfirmTokenCodec(str(getattr(settings, "ops_session_secret", "") or "")),
        audit=audit,
    )

    store = ObservabilityStore(database)
    probe = ServiceHealthProbe(provider)
    from contexts.medical_qa.composition import PIPELINE_VERSION
    from contexts.medical_qa.infrastructure.kb_manifest import load_manifest

    observability = ObservabilityService(
        settings=settings,
        store=store,
        probe=probe,
        maintenance=maintenance.snapshot,
        active_tasks=tasks.active_count,
        manifest=lambda: load_manifest(manifest_path),
        kb_version=lambda: str(load_manifest(manifest_path).get("kb_version") or ""),
        pipeline_version=PIPELINE_VERSION,
        warmup_report=lambda: getattr(provider(), "warmup_report", None) if provider() is not None else None,
    )

    knowledge = KnowledgeService(
        catalog=RELATION_CATALOG,
        schema_probe=_schema_probe(provider),
        preview=_preview_builder(provider),
        check=_graph_check(provider),
        tasks=tasks,
    )

    config = ConfigService(
        store=ConfigStore(settings=settings, db=database),
        settings=settings,
        audit=audit,
        uow=uow,
        cache=lambda: getattr(getattr(provider(), "dependencies", None), "cache", None),
    )
    errors = ErrorService(store=store)

    prompts: dict[str, str] = {}
    try:
        from contexts.medical_qa.application.answer_generator import ANSWER_SYSTEM

        prompts["answer_system"] = ANSWER_SYSTEM
    except Exception:  # prompt 常量改名时不让后台起不来
        prompts = {}

    capabilities = CapabilityService(
        settings=settings,
        knowledge=knowledge,
        tasks=tasks,
        eval_runner=None,
        prompts=prompts,
        reports_dir=Path(settings.eval_dir) / "reports",
    )
    accounts = AccountService(
        users=users, tokens=tokens, sessions=sessions, hasher=Pbkdf2PasswordHasher(),
        audit=audit, uow=uow,
    )

    sampler = HealthSampler(
        observability.sample,
        interval_seconds=60.0,
        purge=store.purge_health,
        retention_days=7,
    )
    return OpsContext(
        db=database,
        auth=auth,
        audit=audit,
        users=users,
        sessions=sessions,
        tokens=tokens,
        tasks=tasks,
        observability=observability,
        documents=documents,
        knowledge=knowledge,
        config=config,
        errors=errors,
        capabilities=capabilities,
        accounts=accounts,
        maintenance=maintenance,
        sampler=sampler,
        runner=runner,
    )


def _insert_middlewares(app: Any, *, api_prefix: str) -> None:
    """插到 ``RequestId`` 内侧：Maintenance → ErrorCapture → Identity。"""
    from starlette.middleware import Middleware

    if getattr(app, "middleware_stack", None) is not None:
        raise RuntimeError("mount_ops 必须在应用启动（首个请求）之前调用")
    stack = list(app.user_middleware)
    index = next(
        (i for i, item in enumerate(stack) if item.cls.__name__ == "RequestIdMiddleware"),
        None,
    )
    additions = [
        Middleware(MaintenanceMiddleware, api_prefix=api_prefix),
        Middleware(ErrorCaptureMiddleware, api_prefix=api_prefix),
        Middleware(IdentityMiddleware, api_prefix=api_prefix),
    ]
    if index is None:
        for item in additions:
            app.add_middleware(item.cls, **item.kwargs)
        return
    stack[index + 1 : index + 1] = additions
    app.user_middleware = stack


def mount_ops(
    app: Any, *, settings: Settings | None = None, db_path: Path | str | None = None
) -> OpsContext:
    """把运维控制台挂到既有 FastAPI 应用上（只调一次）。"""
    cfg: Settings = settings if settings is not None else app.state.settings
    context = build_ops_context(
        settings=cfg,
        db_path=db_path,
        service_provider=lambda: getattr(app.state, "qa_service", None),
    )
    app.state.ops = context

    _insert_middlewares(app, api_prefix=cfg.api_prefix)
    register_ops_exception_handlers(app)
    app.include_router(build_auth_router(), prefix=cfg.api_prefix)
    app.include_router(build_admin_router(), prefix=cfg.api_prefix)

    interrupted = context.tasks.recover_interrupted()
    if interrupted:
        logger.warning("重启恢复：%s 个任务置为 interrupted", interrupted)
    if cfg.app_env != "test" and context.sampler is not None:
        context.sampler.start()
    logger.info("运维控制台已挂载（采样=%s，env=%s）", cfg.app_env != "test", cfg.app_env)
    return context

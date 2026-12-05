"""ops_console 声明式路由表（A1）。

冻结约束：
- ``/api/v1/admin/*`` 一律由 :data:`ADMIN_ROUTES` 生成并挂 ``Depends`` 权限依赖，
  handler 本身**不**做权限判断，只调 ``require(resource, action)``；
- ``permission`` 必须非空且落在 ``domain.policy.PERMISSIONS`` 目录里；
- 非 ``/admin/*`` 的运维路由（``/auth/*``、``/me``）登记在 :data:`AUTH_ROUTES`，
  ``permission`` 允许为空（表示「只要求已认证」或「公开」）；
- :func:`verify_admin_routes` 是元测试的断言入口：
  ``app.routes`` 中每条 ``/api/v1/admin/*`` 都必须在表内且 permission 非空。

A1 只落地鉴权路由；``ADMIN_ROUTES`` 为空（A2~A6 逐条登记）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from contexts.ops_console.domain.policy import PERMISSIONS
from contexts.ops_console.interfaces import admin_handlers, auth_handlers
from contexts.ops_console.interfaces.dependencies import require, require_authenticated

__all__ = [
    "ADMIN_ROUTES",
    "AUTH_ROUTES",
    "RouteSpec",
    "build_admin_router",
    "build_auth_router",
    "iter_route_keys",
    "verify_admin_routes",
]


@dataclass(frozen=True)
class RouteSpec:
    """一条运维路由的声明。

    ``permission`` 为空表示「只要求已认证」（或 ``authenticated=False`` 的公开路由）；
    ``/api/v1/admin/*`` 的 ``permission`` **不得**为空。
    """

    method: str
    path: str
    permission: str
    handler: Callable[..., Any]
    authenticated: bool = True


#: 非 /admin/* 的运维路由（A1 鉴权）。
AUTH_ROUTES: list[RouteSpec] = [
    RouteSpec("POST", "/auth/login", "", auth_handlers.login, authenticated=False),
    RouteSpec("POST", "/auth/logout", "", auth_handlers.logout),
    RouteSpec("POST", "/auth/password", "", auth_handlers.change_password),
    RouteSpec("GET", "/me", "", auth_handlers.me),
]

#: ``/api/v1/admin/*`` 路由（A2~A6 逐条登记，permission 不得为空）。
ADMIN_ROUTES: list[RouteSpec] = [
    # A2 只读观测
    RouteSpec("GET", "/admin/overview", "overview:read", admin_handlers.overview),
    RouteSpec("GET", "/admin/runtime/info", "runtime:read", admin_handlers.runtime_info),
    RouteSpec("GET", "/admin/health/current", "health:read", admin_handlers.health_current),
    RouteSpec("GET", "/admin/health/history", "health:read", admin_handlers.health_history),
    RouteSpec("POST", "/admin/health/probe", "health:probe", admin_handlers.health_probe),
    RouteSpec("GET", "/admin/metrics/summary", "metrics:read", admin_handlers.metrics_summary),
    RouteSpec("GET", "/admin/versions", "versions:read", admin_handlers.versions),
    # A3 知识（只读）
    RouteSpec("GET", "/admin/graph/schema", "graph:read", admin_handlers.graph_schema),
    RouteSpec("GET", "/admin/graph/catalog", "graph:read", admin_handlers.graph_catalog),
    RouteSpec("POST", "/admin/graph/catalog/check", "graph:check", admin_handlers.graph_check),
    RouteSpec("GET", "/admin/graph/preview", "graph:read", admin_handlers.graph_preview),
    RouteSpec("GET", "/admin/graph/sample", "graph:read", admin_handlers.graph_sample),
    # A3 资料
    RouteSpec("GET", "/admin/documents", "documents:read", admin_handlers.documents),
    RouteSpec("POST", "/admin/documents/register", "documents:register", admin_handlers.documents_register),
    RouteSpec("POST", "/admin/documents/preflight", "documents:read", admin_handlers.documents_preflight),
    RouteSpec("POST", "/admin/documents/ingest", "documents:ingest", admin_handlers.documents_ingest),
    RouteSpec("POST", "/admin/documents/reindex", "documents:reindex", admin_handlers.documents_reindex),
    RouteSpec("GET", "/admin/documents/{doc_id}/chunks", "documents:read", admin_handlers.documents_chunks),
    RouteSpec(
        "POST",
        "/admin/documents/archive-candidates",
        "documents:read",
        admin_handlers.documents_archive_candidates,
    ),
    # A3 任务
    RouteSpec("GET", "/admin/tasks", "tasks:read", admin_handlers.tasks_list),
    RouteSpec("GET", "/admin/tasks/{task_id}", "tasks:read", admin_handlers.task_detail),
    RouteSpec("GET", "/admin/tasks/{task_id}/events", "tasks:read", admin_handlers.task_events),
    RouteSpec("POST", "/admin/tasks/{task_id}/cancel", "tasks:cancel", admin_handlers.task_cancel),
    # A4 配置
    RouteSpec("GET", "/admin/config", "config:read", admin_handlers.config_get),
    RouteSpec("GET", "/admin/config/changes", "config:read", admin_handlers.config_changes),
    RouteSpec("POST", "/admin/config/requests", "config:request", admin_handlers.config_request),
    RouteSpec(
        "POST",
        "/admin/config/requests/{request_id}/applied",
        "config:write",
        admin_handlers.config_applied,
    ),
    RouteSpec("PUT", "/admin/config", "config:write", admin_handlers.config_put),
    RouteSpec("POST", "/admin/cache/clear", "cache:clear", admin_handlers.cache_clear),
    # A5 异常
    RouteSpec("GET", "/admin/errors", "errors:read", admin_handlers.errors_list),
    RouteSpec("GET", "/admin/errors/{request_id}", "errors:read", admin_handlers.error_detail),
    # A6 能力 / 评测
    RouteSpec("GET", "/admin/capabilities", "capabilities:read", admin_handlers.capabilities),
    RouteSpec("GET", "/admin/prompts", "prompts:read", admin_handlers.prompts),
    RouteSpec("POST", "/admin/eval/run", "eval:run", admin_handlers.eval_run),
    RouteSpec("GET", "/admin/eval/reports", "eval:read", admin_handlers.eval_reports),
    # A6 账号 / 令牌
    RouteSpec("GET", "/admin/users", "users:read", admin_handlers.users_list),
    RouteSpec("POST", "/admin/users", "users:write", admin_handlers.users_create),
    RouteSpec("PUT", "/admin/users/{user_id}", "users:write", admin_handlers.users_update),
    RouteSpec(
        "POST",
        "/admin/users/{user_id}/reset-password",
        "users:write",
        admin_handlers.users_reset_password,
    ),
    RouteSpec("GET", "/admin/tokens", "tokens:read", admin_handlers.tokens_list),
    RouteSpec("POST", "/admin/tokens", "tokens:write", admin_handlers.tokens_create),
    RouteSpec("DELETE", "/admin/tokens/{token_id}", "tokens:write", admin_handlers.tokens_revoke),
]


def _dependencies(spec: RouteSpec) -> list[Any]:
    from fastapi import Depends

    if spec.permission:
        resource, _, action = spec.permission.partition(":")
        return [Depends(require(resource, action))]
    if spec.authenticated:
        return [Depends(require_authenticated())]
    return []


def _add(router: Any, spec: RouteSpec) -> None:
    router.add_api_route(
        spec.path,
        spec.handler,
        methods=[spec.method],
        dependencies=_dependencies(spec),
    )


def build_auth_router() -> Any:
    """按 :data:`AUTH_ROUTES` 生成 ``APIRouter``。"""
    from fastapi import APIRouter

    router = APIRouter()
    for spec in AUTH_ROUTES:
        _add(router, spec)
    return router


def build_admin_router() -> Any:
    """按 :data:`ADMIN_ROUTES` 生成 ``APIRouter``。"""
    from fastapi import APIRouter

    router = APIRouter()
    for spec in ADMIN_ROUTES:
        _add(router, spec)
    return router


def _walk(routes: Any, prefix: str, keys: set[tuple[str, str]]) -> None:
    for route in routes or ():
        # FastAPI 新版把 include_router 记为 _IncludedRouter（不展开 routes），需递归展开
        original = getattr(route, "original_router", None)
        if original is not None:
            context = getattr(route, "include_context", None)
            _walk(getattr(original, "routes", ()), prefix + (getattr(context, "prefix", "") or ""), keys)
            continue
        path = getattr(route, "path", None)
        if not path:
            continue
        full_path = prefix + path
        for method in getattr(route, "methods", None) or ():
            keys.add((str(method).upper(), full_path))
        sub_app = getattr(route, "app", None)
        if sub_app is not None and hasattr(sub_app, "routes"):
            _walk(sub_app.routes, full_path, keys)


def iter_route_keys(app: Any) -> set[tuple[str, str]]:
    """返回应用上真实挂载的全部 ``(METHOD, 完整路径)``。

    FastAPI 的 ``include_router`` 在新版里以 ``_IncludedRouter`` 形式保留，
    直接遍历 ``app.routes`` 拿不到被包含路由，因此这里递归展开。
    """
    keys: set[tuple[str, str]] = set()
    _walk(getattr(app, "routes", ()), "", keys)
    return keys


def _full_path(spec_path: str, admin_prefix: str) -> str:
    """把表内相对路径（``/admin/xxx``）还原成挂载后的完整路径（``/api/v1/admin/xxx``）。"""
    if spec_path.startswith(admin_prefix):
        return spec_path
    base = admin_prefix[: -len("/admin")] if admin_prefix.endswith("/admin") else admin_prefix
    return f"{base}{spec_path}"


def verify_admin_routes(app: Any, *, admin_prefix: str = "/api/v1/admin") -> list[str]:
    """元测试入口：返回问题列表（空 = 全部合规）。

    检查：
    1. ``app.routes`` 中每条 ``/api/v1/admin/*`` 路由都在 :data:`ADMIN_ROUTES` 内；
    2. 表内每条路由的 ``permission`` 非空且在 :data:`PERMISSIONS` 目录里；
    3. 表内每条路由都真的挂上了（不多不少）。
    """
    problems: list[str] = []
    declared = {(spec.method.upper(), _full_path(spec.path, admin_prefix)) for spec in ADMIN_ROUTES}

    mounted: set[tuple[str, str]] = set()
    for method, path in iter_route_keys(app):
        if not path.startswith(admin_prefix):
            continue
        mounted.add((method, path))
        if (method, path) not in declared:
            problems.append(f"未登记的 admin 路由: {method} {path}")

    for spec in ADMIN_ROUTES:
        if not spec.permission:
            problems.append(f"admin 路由缺少权限声明: {spec.method} {spec.path}")
        elif spec.permission not in PERMISSIONS:
            problems.append(f"admin 路由权限不在目录内: {spec.method} {spec.path} -> {spec.permission}")
        if (spec.method.upper(), _full_path(spec.path, admin_prefix)) not in mounted:
            problems.append(f"已登记但未挂载: {spec.method} {spec.path}")
    return problems

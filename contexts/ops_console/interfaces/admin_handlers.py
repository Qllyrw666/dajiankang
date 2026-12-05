"""A2~A6 admin 接口 handler（薄封装：只调 ``app.state.ops`` 上的用例，不做权限判断）。

约定：
- 权限由 ``ADMIN_ROUTES`` 挂的 ``require(resource, action)`` 负责，handler 内**不判断角色**；
- 身份从中间件写入的 ``request.state.identity`` 取（``Depends(_current_identity)``），
  不重复解析 Cookie/Bearer；
- 请求体一律 ``extra="forbid"``（DTO 定义在 ``interfaces.schemas``）；
- 返回字典的字段必须与 DTO 完全一致（多字段会被前端契约测试抓到）。
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import Depends, Query, Request

from contexts.medical_qa.interfaces.errors import get_request_id
from contexts.ops_console.domain.errors import NotFoundError, ValidationError
from contexts.ops_console.domain.models import ANONYMOUS, Identity
from contexts.ops_console.interfaces.schemas import (
    ConfigAppliedRequest,
    ConfigRequestCreate,
    ConfigWriteRequest,
    DocumentRegisterRequest,
    EvalRunRequest,
    IngestRequest,
    PreflightRequest,
    TokenCreateRequest,
    UserCreateRequest,
    UserUpdateRequest,
)

__all__ = ["actor_of"]

_MAX_LIMIT = 200


def _ops(request: Request) -> Any:
    return request.app.state.ops


async def _current_identity(request: Request) -> Identity:
    """复用中间件解析结果；缺失（未挂中间件）时按匿名处理。"""
    return getattr(request.state, "identity", ANONYMOUS)


def _actor(request: Request, identity: Identity) -> dict[str, Any]:
    return {
        "id": identity.user_id,
        "username": identity.username,
        "role": identity.role.value if identity.role is not None else None,
        "auth_method": identity.auth_method,
        "ip": request.client.host if request.client else None,
        "ua": (request.headers.get("user-agent") or "")[:200] or None,
    }


def actor_of(request: Request, identity: Identity) -> dict[str, Any]:
    """公开给路由层的身份上下文构造器。"""
    return _actor(request, identity)


def _limit(value: int | None, *, default: int = 50) -> int:
    return max(1, min(int(value or default), _MAX_LIMIT))


IdentityDep = Depends(_current_identity)


# --------------------------------------------------------------------------- A2 观测


async def overview(request: Request) -> dict[str, Any]:
    return _ops(request).observability.overview()


async def runtime_info(request: Request) -> dict[str, Any]:
    return _ops(request).observability.runtime_info()


async def health_current(request: Request) -> dict[str, Any]:
    return _ops(request).observability.current_health()


async def health_history(request: Request, window: str = "24h") -> dict[str, Any]:
    return _ops(request).observability.health_history(window)


async def health_probe(request: Request) -> dict[str, Any]:
    return _ops(request).observability.manual_probe()


async def metrics_summary(request: Request, range: str = Query(default="24h")) -> dict[str, Any]:
    return _ops(request).observability.metrics(range)


async def versions(request: Request) -> dict[str, Any]:
    return _ops(request).observability.versions()


# --------------------------------------------------------------------------- A3 知识


async def graph_schema(request: Request) -> dict[str, Any]:
    return _ops(request).knowledge.schema()


async def graph_catalog(request: Request) -> dict[str, Any]:
    return _ops(request).knowledge.schema()


async def graph_check(request: Request, identity: Identity = IdentityDep) -> dict[str, Any]:
    return _ops(request).knowledge.start_check(
        actor=_actor(request, identity), request_id=get_request_id(request)
    )


async def graph_preview(
    request: Request, query_type: str = "", subject: str = "", limit: int = 10
) -> dict[str, Any]:
    if not query_type:
        raise ValidationError("query_type 不能为空。")
    return _ops(request).knowledge.preview(query_type, subject, limit=_limit(limit, default=10))


async def graph_sample(request: Request, intent: str = "") -> dict[str, Any]:
    return _ops(request).knowledge.sample(intent)


# --------------------------------------------------------------------------- A3 资料


async def documents(request: Request) -> dict[str, Any]:
    return _ops(request).documents.documents()


async def documents_register(
    request: Request, payload: DocumentRegisterRequest, identity: Identity = IdentityDep
) -> dict[str, Any]:
    return _ops(request).documents.register(
        payload.path, actor=_actor(request, identity), request_id=get_request_id(request)
    )


async def documents_preflight(request: Request, payload: PreflightRequest) -> dict[str, Any]:
    identity = await _current_identity(request)
    return _ops(request).documents.preflight(payload.doc_ids, payload.mode, user_id=identity.user_id)


async def documents_ingest(
    request: Request, payload: IngestRequest, identity: Identity = IdentityDep
) -> dict[str, Any]:
    return _ops(request).documents.ingest(
        payload.doc_ids,
        payload.mode,
        payload.confirm_token,
        actor=_actor(request, identity),
        request_id=get_request_id(request),
    )


async def documents_reindex(request: Request, identity: Identity = IdentityDep) -> dict[str, Any]:
    return _ops(request).documents.reindex(
        actor=_actor(request, identity), request_id=get_request_id(request)
    )


async def documents_chunks(request: Request, doc_id: str, limit: int = 5) -> dict[str, Any]:
    return _ops(request).documents.chunks(doc_id, limit=_limit(limit, default=5))


async def documents_archive_candidates(request: Request) -> dict[str, Any]:
    return _ops(request).documents.archive_candidates()


# --------------------------------------------------------------------------- A3 任务


async def tasks_list(
    request: Request,
    status: str | None = None,
    lane: str | None = None,
    task_type: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    rows, total = _ops(request).tasks.list_tasks(
        status=status, lane=lane, task_type=task_type, limit=_limit(limit)
    )
    return {"tasks": [_task_item(row) for row in rows], "total": total}


async def task_detail(request: Request, task_id: str) -> dict[str, Any]:
    row = _ops(request).tasks.get(task_id)
    if row is None:
        raise NotFoundError("任务不存在。")
    item = _task_item(row)
    item["params"] = json.loads(row.get("params_json") or "{}")
    item["result"] = json.loads(row["result_json"]) if row.get("result_json") else None
    item["idem_key"] = row.get("idem_key")
    return item


async def task_events(request: Request, task_id: str, after_seq: int = 0) -> dict[str, Any]:
    rows = _ops(request).tasks.events(task_id, int(after_seq))
    last = rows[-1]["seq"] if rows else int(after_seq)
    return {"task_id": task_id, "after_seq": int(after_seq), "events": rows, "last_seq": last}


async def task_cancel(request: Request, task_id: str, identity: Identity = IdentityDep) -> dict[str, Any]:
    return _ops(request).tasks.cancel(
        task_id, actor=_actor(request, identity), request_id=get_request_id(request)
    )


def _task_item(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "type": str(row["type"]),
        "lane": str(row["lane"]),
        "status": str(row["status"]),
        "progress": int(row.get("progress") or 0),
        "created_at": str(row.get("created_at") or ""),
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
        "cancel_requested_at": row.get("cancel_requested_at"),
        "checkpoint": row.get("checkpoint"),
        "error_code": row.get("error_code"),
        "error_message": row.get("error_message"),
        "request_id": row.get("request_id"),
        "created_by": row.get("created_by"),
    }


# --------------------------------------------------------------------------- A4 配置


async def config_get(request: Request) -> dict[str, Any]:
    return _ops(request).config.snapshot()


async def config_changes(request: Request, limit: int = 50) -> dict[str, Any]:
    return _ops(request).config.changes(limit=_limit(limit))


async def config_request(
    request: Request, payload: ConfigRequestCreate, identity: Identity = IdentityDep
) -> dict[str, Any]:
    return _ops(request).config.request(
        key=payload.key,
        requested_value=payload.requested_value,
        reason=payload.reason,
        actor=_actor(request, identity),
        request_id=get_request_id(request),
    )


async def config_applied(
    request: Request,
    request_id: int,
    payload: ConfigAppliedRequest,
    identity: Identity = IdentityDep,
) -> dict[str, Any]:
    return _ops(request).config.apply_request(
        int(request_id),
        note=payload.applied_note,
        actor=_actor(request, identity),
        request_id_value=get_request_id(request),
    )


async def config_put(
    request: Request, payload: ConfigWriteRequest, identity: Identity = IdentityDep
) -> dict[str, Any]:
    return _ops(request).config.write(
        payload.values, actor=_actor(request, identity), request_id=get_request_id(request)
    )


async def cache_clear(request: Request, identity: Identity = IdentityDep) -> dict[str, Any]:
    return _ops(request).config.clear_cache(
        actor=_actor(request, identity), request_id=get_request_id(request)
    )


# --------------------------------------------------------------------------- A5 异常


async def errors_list(
    request: Request,
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = None,
    code: str | None = None,
    http_status: int | None = None,
    query_type: str | None = None,
    request_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    return _ops(request).errors.list(
        start=from_,
        end=to,
        code=code,
        http_status=http_status,
        query_type=query_type,
        request_id=request_id,
        limit=_limit(limit),
        offset=max(0, int(offset)),
    )


async def error_detail(request: Request, request_id: str) -> dict[str, Any]:
    return _ops(request).errors.detail(request_id)


# --------------------------------------------------------------------------- A6 能力


async def capabilities(request: Request) -> dict[str, Any]:
    return _ops(request).capabilities.capabilities()


async def prompts(request: Request) -> dict[str, Any]:
    return _ops(request).capabilities.prompt_fingerprints()


async def eval_run(
    request: Request, payload: EvalRunRequest, identity: Identity = IdentityDep
) -> dict[str, Any]:
    return _ops(request).capabilities.start_eval(
        suite=payload.suite,
        limit=payload.limit,
        actor=_actor(request, identity),
        request_id=get_request_id(request),
    )


async def eval_reports(request: Request) -> dict[str, Any]:
    return _ops(request).capabilities.reports()


# --------------------------------------------------------------------------- A6 账号


async def users_list(request: Request, limit: int = 100) -> dict[str, Any]:
    return _ops(request).accounts.list_users(limit=_limit(limit, default=100))


async def users_create(
    request: Request, payload: UserCreateRequest, identity: Identity = IdentityDep
) -> dict[str, Any]:
    return _ops(request).accounts.create_user(
        username=payload.username,
        display_name=payload.display_name,
        role=payload.role,
        password=payload.password,
        actor=_actor(request, identity),
        request_id=get_request_id(request),
    )


async def users_update(
    request: Request, user_id: int, payload: UserUpdateRequest, identity: Identity = IdentityDep
) -> dict[str, Any]:
    return _ops(request).accounts.update_user(
        int(user_id),
        role=payload.role,
        is_active=payload.is_active,
        actor=_actor(request, identity),
        request_id=get_request_id(request),
    )


async def users_reset_password(
    request: Request, user_id: int, identity: Identity = IdentityDep
) -> dict[str, Any]:
    return _ops(request).accounts.reset_password(
        int(user_id), actor=_actor(request, identity), request_id=get_request_id(request)
    )


async def tokens_list(request: Request, limit: int = 100) -> dict[str, Any]:
    return _ops(request).accounts.list_tokens(limit=_limit(limit, default=100))


async def tokens_create(
    request: Request, payload: TokenCreateRequest, identity: Identity = IdentityDep
) -> dict[str, Any]:
    return _ops(request).accounts.create_token(
        name=payload.name,
        scope=payload.scope,
        expires_at=payload.expires_at,
        actor=_actor(request, identity),
        request_id=get_request_id(request),
    )


async def tokens_revoke(
    request: Request, token_id: int, identity: Identity = IdentityDep
) -> dict[str, Any]:
    _ops(request).accounts.revoke_token(
        int(token_id), actor=_actor(request, identity), request_id=get_request_id(request)
    )
    return {"revoked": True}

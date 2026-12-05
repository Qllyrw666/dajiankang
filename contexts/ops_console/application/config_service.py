"""A4 配置用例：快照 / 变更申请 / 回填 / （开关放开后）直写 / 缓存清理。

首期策略（冻结）：**只申请、回填才落盘**；``PUT /admin/config`` 需
``Settings.config_write_enabled=true`` 才可用，否则 403。
所有写操作同步写审计（同一事务），审计失败即操作失败。
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from contexts.ops_console.domain.errors import PermissionDenied
from contexts.ops_console.domain.models import AuditEntry

__all__ = ["ConfigService"]


class ConfigService:
    """配置用例。"""

    def __init__(self, *, store: Any, settings: Any, audit: Any, uow: Any, cache: Callable[[], Any] | None = None) -> None:
        self._store = store
        self._settings = settings
        self._audit = audit
        self._uow = uow
        self._cache = cache or (lambda: None)

    # ------------------------------------------------------------------ 读

    def snapshot(self) -> dict[str, Any]:
        return self._store.snapshot()

    def changes(self, *, limit: int = 100) -> dict[str, Any]:
        rows = self._store.list_requests(limit=limit)
        items = [
            {
                "id": int(row["id"]),
                "key": str(row["key"]),
                "current_value": row.get("current_value"),
                "requested_value": str(row["requested_value"]),
                "reason": row.get("reason"),
                "requested_by": row.get("requested_by"),
                "requested_at": str(row["requested_at"]),
                "applied_at": row.get("applied_at"),
                "applied_by": row.get("applied_by"),
                "status": str(row.get("status") or "requested"),
                "applied_note": row.get("applied_note"),
                "request_id": row.get("request_id"),
            }
            for row in rows
        ]
        return {"changes": items, "total": len(items)}

    # ------------------------------------------------------------------ 申请 / 回填

    def request(
        self,
        *,
        key: str,
        requested_value: str,
        reason: str,
        actor: Mapping[str, Any],
        request_id: str | None,
    ) -> dict[str, Any]:
        result = self._store.create_request(
            key=key,
            requested_value=requested_value,
            reason=reason,
            requested_by=actor.get("id"),
            request_id=request_id,
        )
        self._audit_write(
            actor=actor,
            request_id=request_id,
            action="config:request",
            target=str(result["id"]),
            after={"key": key, "requested_value": requested_value},
            reason=reason,
        )
        return result

    def apply_request(
        self, request_id: int, *, note: str, actor: Mapping[str, Any], request_id_value: str | None
    ) -> dict[str, Any]:
        row = self._store.get_request(request_id)
        result = self._store.apply_request(
            int(request_id), applied_by=actor.get("id"), note=note
        )
        self._audit_write(
            actor=actor,
            request_id=request_id_value,
            action="config:apply",
            target=str(request_id),
            before={"status": row.get("status")},
            after={"status": result["status"], "note": note},
            reason=note,
        )
        return result

    # ------------------------------------------------------------------ 直写 / 缓存

    def write(self, values: Mapping[str, Any], *, actor: Mapping[str, Any], request_id: str | None) -> dict[str, Any]:
        if not bool(getattr(self._settings, "config_write_enabled", False)):
            raise PermissionDenied("配置直写未开启：请走「申请 → 回填」流程。")
        before = self._store.overrides()
        self._store.write_override(values)
        self._audit_write(
            actor=actor,
            request_id=request_id,
            action="config:write",
            target="runtime/config_override.json",
            before=before,
            after=dict(values),
            reason="直接写入（config_write_enabled=true）",
        )
        return {"written": sorted(values), "override_path": self._store.snapshot()["override_path"]}

    def clear_cache(self, *, actor: Mapping[str, Any], request_id: str | None) -> dict[str, Any]:
        cache = self._cache()
        cleared = 0
        if cache is not None:
            for name in ("clear", "flush", "reset"):
                fn = getattr(cache, name, None)
                if callable(fn):
                    try:
                        result = fn()
                        cleared = int(result) if isinstance(result, (int, float)) else 1
                    except Exception:
                        cleared = 0
                    break
        self._audit_write(
            actor=actor,
            request_id=request_id,
            action="cache:clear",
            target="L1+L2",
            before=None,
            after={"cleared": cleared},
            reason=None,
        )
        return {"cleared": cleared, "scope": "l1+l2"}

    # ------------------------------------------------------------------ 审计

    def _audit_write(
        self,
        *,
        actor: Mapping[str, Any],
        request_id: str | None,
        action: str,
        target: str,
        before: Any = None,
        after: Any = None,
        reason: str | None = None,
    ) -> None:
        entry = AuditEntry(
            action=action,
            resource="config",
            auth_method=str(actor.get("auth_method") or "cookie"),
            actor_id=actor.get("id"),
            actor_username=actor.get("username"),
            role=str(actor.get("role") or ""),
            target=target,
            before=before if isinstance(before, dict) else None,
            after=after if isinstance(after, dict) else None,
            reason=reason,
            ip=actor.get("ip"),
            ua=actor.get("ua"),
            request_id=request_id,
        )
        self._uow.run(lambda tx: self._audit.record(tx, entry.to_payload()))

"""A5 错误流水用例。

口径（冻结）：
- 只收**真异常**：5xx / 504 / 429 / 未捕获异常（degraded 由接入点显式标记）；
- ``no_result`` / ``insufficient_evidence`` / ``unsupported`` **不进**错误流水，只进指标；
- 详情不含堆栈、异常文本、问题原文、连接串。
"""

from __future__ import annotations

from typing import Any, Mapping

from contexts.ops_console.domain.clock import now_iso
from contexts.ops_console.domain.errors import NotFoundError

__all__ = ["ErrorService"]


def _kind_of(row: Mapping[str, Any]) -> str:
    kind = str(row.get("kind") or "")
    if kind:
        return kind
    status = int(row.get("http_status") or 0)
    if status == 429:
        return "rate_limited"
    if status == 504:
        return "timeout"
    if status >= 500:
        return "server_error"
    return "unhandled"


def _item(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": int(row.get("id") or 0),
        "ts": str(row.get("ts") or ""),
        "request_id": str(row.get("request_id") or ""),
        "code": str(row.get("code") or "INTERNAL_ERROR"),
        "http_status": int(row.get("http_status") or 500),
        "query_type": row.get("query_type"),
        "elapsed_ms": row.get("elapsed_ms"),
        "reliability": row.get("reliability"),
        "degraded": bool(row.get("degraded")),
        "kind": _kind_of(row),
    }


class ErrorService:
    """错误流水读写（写入口供中间件调用，属有界的尽力而为）。"""

    def __init__(self, *, store: Any) -> None:
        self._store = store

    def record(
        self,
        *,
        request_id: str,
        http_status: int,
        code: str,
        kind: str,
        query_type: str | None = None,
        elapsed_ms: float | None = None,
        stages: Mapping[str, float] | None = None,
        sources: Mapping[str, int] | None = None,
        reliability: str | None = None,
        degraded: bool = False,
        degraded_reason: str | None = None,
        error_type: str | None = None,
    ) -> None:
        self._store.add_error_event(
            {
                "ts": now_iso(),
                "request_id": request_id,
                "code": code,
                "http_status": int(http_status),
                "query_type": query_type,
                "elapsed_ms": elapsed_ms,
                "stages": dict(stages or {}),
                "sources": dict(sources or {}),
                "reliability": reliability,
                "degraded": bool(degraded),
                "degraded_reason": degraded_reason,
                "error_type": error_type,
                "kind": kind,
            }
        )

    def list(self, **filters: Any) -> dict[str, Any]:
        rows, total = self._store.error_events(**filters)
        return {"items": [_item(row) for row in rows], "total": total}

    def detail(self, request_id: str) -> dict[str, Any]:
        row = self._store.error_by_request_id(request_id)
        if row is None:
            raise NotFoundError("未找到该 request_id 的错误记录。")
        return {
            "request_id": request_id,
            "ts": str(row.get("ts") or ""),
            "code": str(row.get("code") or "INTERNAL_ERROR"),
            "http_status": int(row.get("http_status") or 500),
            "query_type": row.get("query_type"),
            "elapsed_ms": row.get("elapsed_ms"),
            "stages": row.get("stages") or {},
            "sources": row.get("sources") or {},
            "reliability": row.get("reliability"),
            "degraded": bool(row.get("degraded")),
            "degraded_reason": row.get("degraded_reason"),
            "error_type": row.get("error_type"),
            "kind": _kind_of(row),
        }

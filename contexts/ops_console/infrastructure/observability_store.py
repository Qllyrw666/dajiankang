"""观测数据存储（A2/A5）：健康采样、小时指标、错误流水。

分层：infrastructure 只依赖标准库与本上下文；不 import application / interfaces。
所有写操作走 :meth:`OpsDatabase.with_tx`（``BEGIN IMMEDIATE``）。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Mapping, Sequence

from contexts.ops_console.infrastructure.sqlite_db import OpsDatabase

__all__ = ["ObservabilityStore"]

#: 每次查询返回的最大行数（防止误拉全表）
_MAX_ROWS = 2000


def _dumps(value: Any) -> str:
    return json.dumps(value or {}, ensure_ascii=False, separators=(",", ":"))


class ObservabilityStore:
    """``ops_health_samples`` / ``ops_metrics_hour`` / ``ops_error_events`` 读写。"""

    def __init__(self, db: OpsDatabase) -> None:
        self._db = db

    # ------------------------------------------------------------------ 健康采样

    def add_health_sample(
        self,
        *,
        ts: str,
        kg: bool,
        documents: bool,
        cache: bool,
        status: str,
        latency_ms: float | None,
    ) -> None:
        with self._db.with_tx() as conn:
            conn.execute(
                "INSERT INTO ops_health_samples (ts, kg, documents, cache, status, latency_ms) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (ts, int(kg), int(documents), int(cache), status, latency_ms),
            )

    def health_samples(self, *, since: str, limit: int = 2000) -> list[dict[str, Any]]:
        rows = self._db.connection().execute(
            "SELECT ts, kg, documents, cache, status, latency_ms FROM ops_health_samples "
            "WHERE ts >= ? ORDER BY ts ASC LIMIT ?",
            (since, min(limit, _MAX_ROWS)),
        ).fetchall()
        return [dict(row) for row in rows]

    def latest_health(self) -> dict[str, Any] | None:
        row = self._db.connection().execute(
            "SELECT ts, kg, documents, cache, status, latency_ms FROM ops_health_samples "
            "ORDER BY ts DESC, id DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row is not None else None

    def purge_health(self, *, before: str) -> int:
        with self._db.with_tx() as conn:
            cur = conn.execute("DELETE FROM ops_health_samples WHERE ts < ?", (before,))
            return int(cur.rowcount or 0)

    # ------------------------------------------------------------------ 小时指标

    def upsert_metric_hour(self, row: Mapping[str, Any]) -> None:
        """写入/覆盖一个小时桶（聚合任务按桶重算，天然幂等）。"""
        with self._db.with_tx() as conn:
            conn.execute(
                "INSERT INTO ops_metrics_hour (hour, ask_count, ok_count, error_count, "
                "degraded_count, p50_ms, p95_ms, cache_hit_count, reliability_json, "
                "source_json, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(hour) DO UPDATE SET "
                "ask_count=excluded.ask_count, ok_count=excluded.ok_count, "
                "error_count=excluded.error_count, degraded_count=excluded.degraded_count, "
                "p50_ms=excluded.p50_ms, p95_ms=excluded.p95_ms, "
                "cache_hit_count=excluded.cache_hit_count, reliability_json=excluded.reliability_json, "
                "source_json=excluded.source_json, updated_at=excluded.updated_at",
                (
                    row["hour"],
                    int(row.get("ask_count", 0)),
                    int(row.get("ok_count", 0)),
                    int(row.get("error_count", 0)),
                    int(row.get("degraded_count", 0)),
                    row.get("p50_ms"),
                    row.get("p95_ms"),
                    int(row.get("cache_hit_count", 0)),
                    _dumps(row.get("reliability")),
                    _dumps(row.get("sources")),
                    row["updated_at"],
                ),
            )

    def metric_hours(self, *, since: str, until: str | None = None) -> list[dict[str, Any]]:
        sql = (
            "SELECT hour, ask_count, ok_count, error_count, degraded_count, p50_ms, p95_ms, "
            "cache_hit_count, reliability_json, source_json FROM ops_metrics_hour WHERE hour >= ?"
        )
        params: list[Any] = [since]
        if until is not None:
            sql += " AND hour <= ?"
            params.append(until)
        sql += " ORDER BY hour ASC LIMIT ?"
        params.append(_MAX_ROWS)
        rows = self._db.connection().execute(sql, tuple(params)).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["reliability"] = json.loads(item.pop("reliability_json") or "{}")
            item["sources"] = json.loads(item.pop("source_json") or "{}")
            out.append(item)
        return out

    def purge_metrics(self, *, before: str) -> int:
        with self._db.with_tx() as conn:
            cur = conn.execute("DELETE FROM ops_metrics_hour WHERE hour < ?", (before,))
            return int(cur.rowcount or 0)

    # ------------------------------------------------------------------ 错误流水

    def add_error_event(self, event: Mapping[str, Any]) -> int:
        with self._db.with_tx() as conn:
            cur = conn.execute(
                "INSERT INTO ops_error_events (ts, request_id, code, http_status, query_type, "
                "elapsed_ms, stages_json, sources_json, reliability, degraded, degraded_reason, "
                "error_type, kind) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event["ts"],
                    event["request_id"],
                    event.get("code", "INTERNAL_ERROR"),
                    int(event.get("http_status", 500)),
                    event.get("query_type"),
                    event.get("elapsed_ms"),
                    _dumps(event.get("stages")),
                    _dumps(event.get("sources")),
                    event.get("reliability"),
                    int(bool(event.get("degraded", False))),
                    event.get("degraded_reason"),
                    event.get("error_type"),
                    event.get("kind", "server_error"),
                ),
            )
            return int(cur.lastrowid or 0)

    def error_events(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
        code: str | None = None,
        http_status: int | None = None,
        query_type: str | None = None,
        request_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        where: list[str] = []
        params: list[Any] = []
        if start:
            where.append("ts >= ?")
            params.append(start)
        if end:
            where.append("ts <= ?")
            params.append(end)
        if code:
            where.append("code = ?")
            params.append(code)
        if http_status is not None:
            where.append("http_status = ?")
            params.append(http_status)
        if query_type:
            where.append("query_type = ?")
            params.append(query_type)
        if request_id:
            where.append("request_id = ?")
            params.append(request_id)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        conn = self._db.connection()
        total = int(
            conn.execute(f"SELECT COUNT(*) FROM ops_error_events{clause}", tuple(params)).fetchone()[0]
        )
        rows = conn.execute(
            "SELECT id, ts, request_id, code, http_status, query_type, elapsed_ms, reliability, "
            f"degraded, kind FROM ops_error_events{clause} ORDER BY ts DESC, id DESC LIMIT ? OFFSET ?",
            tuple(params) + (min(limit, _MAX_ROWS), max(offset, 0)),
        ).fetchall()
        return [dict(row) for row in rows], total

    def error_by_request_id(self, request_id: str) -> dict[str, Any] | None:
        row = self._db.connection().execute(
            "SELECT * FROM ops_error_events WHERE request_id = ? ORDER BY ts DESC, id DESC LIMIT 1",
            (request_id,),
        ).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["stages"] = json.loads(item.pop("stages_json") or "{}")
        item["sources"] = json.loads(item.pop("sources_json") or "{}")
        return item

    def purge_errors(self, *, before: str) -> int:
        with self._db.with_tx() as conn:
            cur = conn.execute("DELETE FROM ops_error_events WHERE ts < ?", (before,))
            return int(cur.rowcount or 0)

    # ------------------------------------------------------------------ 便捷查询

    def count_errors_since(self, since: str) -> int:
        row = self._db.connection().execute(
            "SELECT COUNT(*) FROM ops_error_events WHERE ts >= ?", (since,)
        ).fetchone()
        return int(row[0])

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        """只读逃生口（仅限本上下文内部使用，禁止写语句）。"""
        assert not sql.lstrip().lower().startswith(("insert", "update", "delete", "drop"))
        rows = self._db.connection().execute(sql, tuple(params)).fetchall()
        return [dict(row) for row in rows]

    def schema_version(self) -> int:
        """运维库 schema 版本（``PRAGMA user_version``）。"""
        row = self._db.connection().execute("PRAGMA user_version").fetchone()
        return int(row[0]) if row is not None else 0

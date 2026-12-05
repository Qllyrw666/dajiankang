"""任务与事件存储（A3）：``ops_tasks`` / ``ops_task_events``。

- 事件表只追加，``seq`` 按任务自增（同一事务内 ``MAX(seq)+1``），天然支持
  ``GET /tasks/{id}/events?after_seq=`` 增量轮询；
- 状态迁移由 :mod:`application.task_service` 负责，这里只做持久化；
- 所有写操作走 ``OpsDatabase.with_tx()``。
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from contexts.ops_console.infrastructure.sqlite_db import OpsDatabase

__all__ = ["SqliteTaskStore"]

#: 允许被更新器修改的列
_UPDATABLE = frozenset(
    {
        "status",
        "progress",
        "started_at",
        "finished_at",
        "cancel_requested_at",
        "checkpoint",
        "error_code",
        "error_message",
        "result_json",
    }
)


def _loads(value: Any) -> Any:
    if value in (None, ""):
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


class SqliteTaskStore:
    """任务仓储（同步、线程内连接）。"""

    def __init__(self, db: OpsDatabase) -> None:
        self._db = db

    # ------------------------------------------------------------------ 读

    def get(self, task_id: str) -> dict[str, Any] | None:
        row = self._db.connection().execute(
            "SELECT * FROM ops_tasks WHERE id = ?", (task_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    def list_tasks(
        self, *, status: str | None = None, lane: str | None = None, task_type: str | None = None,
        limit: int = 50, offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        where: list[str] = []
        params: list[Any] = []
        if status:
            where.append("status = ?")
            params.append(status)
        if lane:
            where.append("lane = ?")
            params.append(lane)
        if task_type:
            where.append("type = ?")
            params.append(task_type)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        conn = self._db.connection()
        total = int(conn.execute(f"SELECT COUNT(*) FROM ops_tasks{clause}", tuple(params)).fetchone()[0])
        rows = conn.execute(
            f"SELECT * FROM ops_tasks{clause} ORDER BY created_at DESC LIMIT ? OFFSET ?",
            tuple(params) + (max(1, min(limit, 200)), max(0, offset)),
        ).fetchall()
        return [dict(row) for row in rows], total

    def events_after(self, task_id: str, after_seq: int = 0) -> list[dict[str, Any]]:
        rows = self._db.connection().execute(
            "SELECT seq, ts, level, event, detail_json FROM ops_task_events "
            "WHERE task_id = ? AND seq > ? ORDER BY seq ASC LIMIT 500",
            (task_id, int(after_seq)),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["detail"] = _loads(item.pop("detail_json"))
            out.append(item)
        return out

    def find_recent_idem(self, idem_key: str, *, since: str) -> dict[str, Any] | None:
        row = self._db.connection().execute(
            "SELECT * FROM ops_tasks WHERE idem_key = ? AND created_at >= ? "
            "ORDER BY created_at DESC LIMIT 1",
            (idem_key, since),
        ).fetchone()
        return dict(row) if row is not None else None

    def count_active(self) -> int:
        row = self._db.connection().execute(
            "SELECT COUNT(*) FROM ops_tasks WHERE status IN ('queued', 'running')"
        ).fetchone()
        return int(row[0])

    # ------------------------------------------------------------------ 写

    def create(self, tx: Any, task: Mapping[str, Any]) -> str:
        tx.execute(
            "INSERT INTO ops_tasks (id, type, lane, status, params_json, idem_key, created_by, "
            "created_at, checkpoint, progress, request_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                task["id"],
                task["type"],
                task["lane"],
                task.get("status", "queued"),
                json.dumps(task.get("params") or {}, ensure_ascii=False, separators=(",", ":")),
                task.get("idem_key"),
                task.get("created_by"),
                task["created_at"],
                None,
                int(task.get("progress", 0)),
                task.get("request_id"),
            ),
        )
        return str(task["id"])

    def update(self, tx: Any, task_id: str, **fields: Any) -> None:
        entries = {key: value for key, value in fields.items() if key in _UPDATABLE}
        if not entries:
            return
        assignments = ", ".join(f"{key} = ?" for key in entries)
        tx.execute(
            f"UPDATE ops_tasks SET {assignments} WHERE id = ?",
            tuple(entries.values()) + (task_id,),
        )

    def append_event(
        self, tx: Any, task_id: str, event: str, detail: Mapping[str, Any] | None = None,
        *, level: str = "info", ts: str = "",
    ) -> int:
        row = tx.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM ops_task_events WHERE task_id = ?", (task_id,)
        ).fetchone()
        seq = int(row[0]) + 1
        tx.execute(
            "INSERT INTO ops_task_events (task_id, seq, ts, level, event, detail_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                task_id,
                seq,
                ts,
                level,
                event,
                json.dumps(detail or {}, ensure_ascii=False, separators=(",", ":")) if detail else None,
            ),
        )
        return seq

    def mark_interrupted(self, *, ts: str) -> int:
        """重启恢复：``queued`` 与 ``running`` 一并置 ``interrupted``（内存队列已丢）。"""
        with self._db.with_tx() as conn:
            cur = conn.execute(
                "UPDATE ops_tasks SET status = 'interrupted', finished_at = ?, "
                "error_message = '进程重启，任务状态已中断' "
                "WHERE status IN ('queued', 'running')",
                (ts,),
            )
            return int(cur.rowcount or 0)

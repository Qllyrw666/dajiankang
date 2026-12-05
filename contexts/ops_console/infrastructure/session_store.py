"""会话存储（``SessionStorePort`` 实现）：``ops_sessions`` 权威可吊销。"""

from __future__ import annotations

from typing import Any, Mapping

from contexts.ops_console.infrastructure.sqlite_db import OpsDatabase

__all__ = ["SqliteSessionStore"]

_COLUMNS = "jti, user_id, role, created_at, last_seen_at, expires_at, revoked_at, ip, ua"


def _row_to_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


class SqliteSessionStore:
    """``ops_sessions`` 仓储。"""

    def __init__(self, db: OpsDatabase) -> None:
        self._db = db

    def create(
        self,
        tx: Any,
        *,
        jti: str,
        user_id: int,
        role: str,
        created_at: str,
        last_seen_at: str,
        expires_at: str,
        ip: str | None,
        ua: str | None,
    ) -> None:
        tx.execute(
            "INSERT INTO ops_sessions (jti, user_id, role, created_at, last_seen_at, expires_at, "
            "revoked_at, ip, ua) VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?)",
            (jti, int(user_id), role, created_at, last_seen_at, expires_at, ip, ua),
        )

    def get(self, jti: str) -> Mapping[str, Any] | None:
        row = self._db.connection().execute(
            f"SELECT {_COLUMNS} FROM ops_sessions WHERE jti = ?", (jti,)
        ).fetchone()
        return _row_to_dict(row)

    def touch(self, tx: Any, jti: str, *, last_seen_at: str, expires_at: str) -> None:
        tx.execute(
            "UPDATE ops_sessions SET last_seen_at = ?, expires_at = ? WHERE jti = ?",
            (last_seen_at, expires_at, jti),
        )

    def revoke(self, tx: Any, jti: str, *, revoked_at: str) -> None:
        tx.execute(
            "UPDATE ops_sessions SET revoked_at = ? WHERE jti = ? AND revoked_at IS NULL",
            (revoked_at, jti),
        )

    def revoke_all_except(
        self, tx: Any, user_id: int, *, except_jti: str | None, revoked_at: str
    ) -> int:
        if except_jti is None:
            cursor = tx.execute(
                "UPDATE ops_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (revoked_at, int(user_id)),
            )
        else:
            cursor = tx.execute(
                "UPDATE ops_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL "
                "AND jti != ?",
                (revoked_at, int(user_id), except_jti),
            )
        return int(cursor.rowcount or 0)

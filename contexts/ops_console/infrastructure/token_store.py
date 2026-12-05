"""API 令牌存储（``TokenStorePort`` 实现）：库内**只存 sha256**。

明文令牌（``xlk_`` + 32 字节随机）只在创建响应里返回一次，
本模块的任何方法都不接收也不返回明文。
"""

from __future__ import annotations

from typing import Any, Mapping

from contexts.ops_console.domain.tokens import hash_token
from contexts.ops_console.infrastructure.sqlite_db import OpsDatabase

__all__ = ["SqliteTokenStore", "hash_token"]

_COLUMNS = (
    "id, user_id, name, token_sha256, scope, created_at, expires_at, revoked_at, "
    "last_used_at, created_by"
)


def _row_to_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


class SqliteTokenStore:
    """``ops_api_tokens`` 仓储。"""

    def __init__(self, db: OpsDatabase) -> None:
        self._db = db

    def create(
        self,
        tx: Any,
        *,
        user_id: int,
        name: str,
        token_sha256: str,
        scope: str,
        created_at: str,
        expires_at: str | None,
        created_by: str | None,
    ) -> int:
        cursor = tx.execute(
            "INSERT INTO ops_api_tokens (user_id, name, token_sha256, scope, created_at, "
            "expires_at, revoked_at, last_used_at, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, ?)",
            (int(user_id), name, token_sha256, scope, created_at, expires_at, created_by),
        )
        return int(cursor.lastrowid)

    def get_by_sha256(self, token_sha256: str) -> Mapping[str, Any] | None:
        row = self._db.connection().execute(
            f"SELECT {_COLUMNS} FROM ops_api_tokens WHERE token_sha256 = ?", (token_sha256,)
        ).fetchone()
        return _row_to_dict(row)

    def get_by_id(self, token_id: int) -> Mapping[str, Any] | None:
        row = self._db.connection().execute(
            f"SELECT {_COLUMNS} FROM ops_api_tokens WHERE id = ?", (int(token_id),)
        ).fetchone()
        return _row_to_dict(row)

    def touch(self, tx: Any, token_id: int, *, last_used_at: str) -> None:
        tx.execute(
            "UPDATE ops_api_tokens SET last_used_at = ? WHERE id = ?",
            (last_used_at, int(token_id)),
        )

    def revoke(self, tx: Any, token_id: int, *, revoked_at: str) -> None:
        tx.execute(
            "UPDATE ops_api_tokens SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
            (revoked_at, int(token_id)),
        )

    def list_tokens(self, *, limit: int = 100) -> tuple[list[dict[str, Any]], int]:
        """令牌列表（只读，**不含** token_sha256 之外的任何明文）。"""
        conn = self._db.connection()
        total = int(conn.execute("SELECT COUNT(*) FROM ops_api_tokens").fetchone()[0])
        rows = conn.execute(
            "SELECT t.id, t.name, t.scope, t.created_at, t.expires_at, t.revoked_at, "
            "t.last_used_at, u.username AS created_by FROM ops_api_tokens t "
            "LEFT JOIN ops_users u ON u.id = t.user_id "
            "ORDER BY t.id DESC LIMIT ?",
            (max(1, min(limit, 200)),),
        ).fetchall()
        return [dict(row) for row in rows], total

"""账号目录（``UserDirectoryPort`` 实现）。

读方法直接用线程内连接；写方法一律要求调用方传入 ``tx``
（由 ``UnitOfWorkPort`` 打开的事务），因此不可能绕过 ``with_tx()``。
"""

from __future__ import annotations

from typing import Any, Mapping

from contexts.ops_console.infrastructure.sqlite_db import OpsDatabase

__all__ = ["SqliteUserDirectory"]

_COLUMNS = (
    "id, username, display_name, role, password_hash, password_salt, pwd_iterations, "
    "must_change_password, is_active, failed_attempts, locked_until, last_login_at, "
    "created_at, updated_at, created_by"
)


def _row_to_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


class SqliteUserDirectory:
    """``ops_users`` 仓储。"""

    def __init__(self, db: OpsDatabase) -> None:
        self._db = db

    def get_by_username(self, username: str) -> Mapping[str, Any] | None:
        row = self._db.connection().execute(
            f"SELECT {_COLUMNS} FROM ops_users WHERE username = ?", (username,)
        ).fetchone()
        return _row_to_dict(row)

    def get_by_id(self, user_id: int) -> Mapping[str, Any] | None:
        row = self._db.connection().execute(
            f"SELECT {_COLUMNS} FROM ops_users WHERE id = ?", (int(user_id),)
        ).fetchone()
        return _row_to_dict(row)

    def count_by_role(self, role: str) -> int:
        row = self._db.connection().execute(
            "SELECT COUNT(*) AS n FROM ops_users WHERE role = ?", (role,)
        ).fetchone()
        return int(row["n"]) if row is not None else 0

    def create(
        self,
        tx: Any,
        *,
        username: str,
        display_name: str,
        role: str,
        password_hash: str,
        password_salt: str,
        pwd_iterations: int,
        must_change_password: bool,
        created_at: str,
        created_by: str | None,
    ) -> int:
        cursor = tx.execute(
            "INSERT INTO ops_users (username, display_name, role, password_hash, password_salt, "
            "pwd_iterations, must_change_password, is_active, failed_attempts, created_at, "
            "updated_at, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?, ?)",
            (
                username,
                display_name,
                role,
                password_hash,
                password_salt,
                int(pwd_iterations),
                1 if must_change_password else 0,
                created_at,
                created_at,
                created_by,
            ),
        )
        return int(cursor.lastrowid)

    def update_password(
        self,
        tx: Any,
        user_id: int,
        *,
        password_hash: str,
        password_salt: str,
        pwd_iterations: int,
        must_change_password: bool,
        updated_at: str,
    ) -> None:
        tx.execute(
            "UPDATE ops_users SET password_hash = ?, password_salt = ?, pwd_iterations = ?, "
            "must_change_password = ?, updated_at = ? WHERE id = ?",
            (
                password_hash,
                password_salt,
                int(pwd_iterations),
                1 if must_change_password else 0,
                updated_at,
                int(user_id),
            ),
        )

    def mark_login(
        self,
        tx: Any,
        user_id: int,
        *,
        last_login_at: str,
        failed_attempts: int,
        locked_until: str | None,
    ) -> None:
        tx.execute(
            "UPDATE ops_users SET last_login_at = ?, failed_attempts = ?, locked_until = ?, "
            "updated_at = ? WHERE id = ?",
            (last_login_at, int(failed_attempts), locked_until, last_login_at, int(user_id)),
        )

    # ------------------------------------------------------------------ A6 用户管理

    def list_users(self, *, limit: int = 100, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        """账号列表（只读，**不含**密码哈希与盐）。"""
        conn = self._db.connection()
        total = int(conn.execute("SELECT COUNT(*) FROM ops_users").fetchone()[0])
        rows = conn.execute(
            "SELECT id, username, display_name, role, is_active, must_change_password, "
            "last_login_at, created_at FROM ops_users ORDER BY id ASC LIMIT ? OFFSET ?",
            (max(1, min(limit, 200)), max(0, offset)),
        ).fetchall()
        return [dict(row) for row in rows], total

    def set_role(self, tx: Any, user_id: int, *, role: str, updated_at: str) -> None:
        tx.execute(
            "UPDATE ops_users SET role = ?, updated_at = ? WHERE id = ?",
            (role, updated_at, int(user_id)),
        )

    def set_active(self, tx: Any, user_id: int, *, is_active: bool, updated_at: str) -> None:
        tx.execute(
            "UPDATE ops_users SET is_active = ?, updated_at = ? WHERE id = ?",
            (1 if is_active else 0, updated_at, int(user_id)),
        )

"""审计（``AuditPort`` 实现）：同步事务落 ``ops_audit_log``。

- ``record(tx, entry)`` 在调用方的事务里写一行，**审计失败即操作失败**（异常上抛 → 回滚）；
- ``count_denied_logins`` 是登录锁定的判定依据：统计 ``action='auth.login'`` 且
  ``result='denied'`` 且 ``actor_username + ip`` 命中、``ts >= since`` 的行数
  （复用审计表，不新增表）。
- 任何字段都不得含密码、令牌明文、连接串、问题原文（application 层已校验）。
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from contexts.ops_console.infrastructure.sqlite_db import OpsDatabase

__all__ = ["LOGIN_ACTION", "SqliteAuditLog"]

#: 登录动作名（锁定判定与审计共用）
LOGIN_ACTION = "auth.login"


def _json_or_none(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class SqliteAuditLog:
    """``ops_audit_log`` 仓储。"""

    def __init__(self, db: OpsDatabase) -> None:
        self._db = db

    def record(self, tx: Any, entry: Mapping[str, Any]) -> None:
        tx.execute(
            "INSERT INTO ops_audit_log (ts, actor_id, actor_username, auth_method, action, "
            "resource, target, before_json, after_json, reason, ip, ua, request_id, result, role) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                str(entry.get("ts") or ""),
                entry.get("actor_id"),
                entry.get("actor_username"),
                str(entry.get("auth_method") or "anonymous"),
                str(entry.get("action") or ""),
                str(entry.get("resource") or ""),
                entry.get("target"),
                _json_or_none(entry.get("before")),
                _json_or_none(entry.get("after")),
                entry.get("reason"),
                entry.get("ip"),
                entry.get("ua"),
                entry.get("request_id"),
                str(entry.get("result") or "ok"),
                entry.get("role"),
            ),
        )

    def count_denied_logins(self, *, username: str, ip: str, since: str) -> int:
        row = self._db.connection().execute(
            "SELECT COUNT(*) AS n FROM ops_audit_log WHERE action = ? AND result = 'denied' "
            "AND actor_username = ? AND ip = ? AND ts >= ?",
            (LOGIN_ACTION, username, ip, since),
        ).fetchone()
        return int(row["n"]) if row is not None else 0

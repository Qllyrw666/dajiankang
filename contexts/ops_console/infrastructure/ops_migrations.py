"""运维库迁移：``PRAGMA user_version`` + 顺序幂等迁移。

约定：
- 每个迁移是一个 :class:`Migration`（版本号 + 语句列表），**只增不改**；
- 只应用 ``version > 当前 user_version`` 的迁移，按版本升序执行；
- 每个迁移在**同一个** ``with_tx()`` 事务里执行 DDL 与 ``PRAGMA user_version``，
  因此要么整体生效要么整体回滚；
- DDL 一律 ``CREATE TABLE/INDEX IF NOT EXISTS``；``ALTER TABLE ADD COLUMN`` 没有
  ``IF NOT EXISTS``，因此 M002 走 :attr:`Migration.apply` 回调做**列存在性守卫**，
  重复执行同样幂等；
- ``M001`` 建 10 张表（账号 / 会话 / 令牌 / 审计 / 任务 / 任务事件 / 健康采样 /
  小时指标 / 错误流水 / 配置申请），``M002`` 补 7 列 + 3 索引。

**schema 的唯一真源**是 ``contexts/ops_console/infrastructure/schema_contract.py``
（``EXPECTED_SCHEMA`` / ``EXPECTED_INDEXES``）；字段语义、命名映射、枚举取值与保留策略见
``contexts/ops_console/docs/schema.md``；一致性由
``tests/unit/test_ops_schema_contract.py`` 守护（列集合全等 + 索引存在 + user_version 单调）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:  # pragma: no cover - 仅类型
    from contexts.ops_console.infrastructure.sqlite_db import OpsDatabase

__all__ = ["MIGRATIONS", "Migration", "apply_migrations", "current_version"]


@dataclass(frozen=True)
class Migration:
    """一个幂等迁移：版本号 + 顺序执行的语句（可选 :attr:`apply` 回调）。

    ``apply`` 用于需要运行时守卫的迁移（如 ``ALTER TABLE ADD COLUMN``）：
    回调在同一个事务里、``statements`` 之后执行。
    """

    version: int
    statements: tuple[str, ...] = ()
    apply: Callable[[Any], None] | None = None


_M001_TABLES: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS ops_users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE,
        display_name TEXT NOT NULL DEFAULT '',
        role TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        password_salt TEXT NOT NULL,
        pwd_iterations INTEGER NOT NULL,
        must_change_password INTEGER NOT NULL DEFAULT 1,
        is_active INTEGER NOT NULL DEFAULT 1,
        failed_attempts INTEGER NOT NULL DEFAULT 0,
        locked_until TEXT,
        last_login_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        created_by TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ops_sessions (
        jti TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL,
        role TEXT NOT NULL,
        created_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        revoked_at TEXT,
        ip TEXT,
        ua TEXT,
        FOREIGN KEY (user_id) REFERENCES ops_users(id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_ops_sessions_user ON ops_sessions(user_id)",
    """
    CREATE TABLE IF NOT EXISTS ops_api_tokens (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        token_sha256 TEXT NOT NULL UNIQUE,
        scope TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        expires_at TEXT,
        revoked_at TEXT,
        created_by TEXT,
        FOREIGN KEY (user_id) REFERENCES ops_users(id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ops_audit_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        actor_id INTEGER,
        actor_username TEXT,
        auth_method TEXT NOT NULL,
        action TEXT NOT NULL,
        resource TEXT NOT NULL,
        target TEXT,
        before_json TEXT,
        after_json TEXT,
        reason TEXT,
        ip TEXT,
        ua TEXT,
        request_id TEXT,
        result TEXT NOT NULL DEFAULT 'ok'
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_ops_audit_ts ON ops_audit_log(ts)",
    """
    CREATE TABLE IF NOT EXISTS ops_tasks (
        id TEXT PRIMARY KEY,
        type TEXT NOT NULL,
        lane TEXT NOT NULL,
        status TEXT NOT NULL,
        params_json TEXT NOT NULL,
        idem_key TEXT,
        created_by INTEGER,
        created_at TEXT NOT NULL,
        started_at TEXT,
        finished_at TEXT,
        cancel_requested_at TEXT,
        checkpoint TEXT,
        error_code TEXT,
        error_message TEXT,
        result_json TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_ops_tasks_status ON ops_tasks(status)",
    "CREATE INDEX IF NOT EXISTS idx_ops_tasks_idem ON ops_tasks(idem_key, created_at)",
    """
    CREATE TABLE IF NOT EXISTS ops_task_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id TEXT NOT NULL,
        seq INTEGER NOT NULL,
        ts TEXT NOT NULL,
        level TEXT NOT NULL DEFAULT 'info',
        event TEXT NOT NULL,
        detail_json TEXT,
        UNIQUE (task_id, seq)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ops_health_samples (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        kg INTEGER NOT NULL,
        documents INTEGER NOT NULL,
        cache INTEGER NOT NULL,
        status TEXT NOT NULL,
        latency_ms REAL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_ops_health_ts ON ops_health_samples(ts)",
    """
    CREATE TABLE IF NOT EXISTS ops_metrics_hour (
        hour TEXT PRIMARY KEY,
        ask_count INTEGER NOT NULL DEFAULT 0,
        error_count INTEGER NOT NULL DEFAULT 0,
        degraded_count INTEGER NOT NULL DEFAULT 0,
        p50_ms REAL,
        p95_ms REAL,
        cache_hit_count INTEGER NOT NULL DEFAULT 0,
        reliability_json TEXT,
        source_json TEXT,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ops_error_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        request_id TEXT NOT NULL,
        code TEXT NOT NULL,
        http_status INTEGER NOT NULL,
        query_type TEXT,
        elapsed_ms REAL,
        stages_json TEXT,
        sources_json TEXT,
        reliability TEXT,
        degraded INTEGER NOT NULL DEFAULT 0,
        degraded_reason TEXT,
        error_type TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_ops_error_ts ON ops_error_events(ts)",
    "CREATE INDEX IF NOT EXISTS idx_ops_error_rid ON ops_error_events(request_id)",
    """
    CREATE TABLE IF NOT EXISTS ops_config_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT NOT NULL,
        current_value TEXT,
        requested_value TEXT NOT NULL,
        reason TEXT,
        requested_by INTEGER,
        requested_at TEXT NOT NULL,
        applied_at TEXT,
        applied_by INTEGER,
        status TEXT NOT NULL DEFAULT 'requested',
        request_id TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_ops_config_key ON ops_config_requests(key, requested_at)",
)

#: M002 补列：(表, 列, ADD COLUMN 的 DDL 片段)。列清单由 D3 裁决冻结。
_M002_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("ops_api_tokens", "last_used_at", "last_used_at TEXT"),
    ("ops_audit_log", "role", "role TEXT"),
    ("ops_tasks", "request_id", "request_id TEXT"),
    ("ops_tasks", "progress", "progress INTEGER NOT NULL DEFAULT 0"),
    ("ops_metrics_hour", "ok_count", "ok_count INTEGER NOT NULL DEFAULT 0"),
    ("ops_error_events", "kind", "kind TEXT"),
    ("ops_config_requests", "applied_note", "applied_note TEXT"),
)

#: M002 补索引：(索引名, 建索引语句)。
_M002_INDEXES: tuple[tuple[str, str], ...] = (
    (
        "idx_ops_sessions_expires",
        "CREATE INDEX IF NOT EXISTS idx_ops_sessions_expires ON ops_sessions(expires_at)",
    ),
    (
        "idx_ops_tasks_request",
        "CREATE INDEX IF NOT EXISTS idx_ops_tasks_request ON ops_tasks(request_id)",
    ),
    (
        "idx_ops_error_kind_ts",
        "CREATE INDEX IF NOT EXISTS idx_ops_error_kind_ts ON ops_error_events(kind, ts)",
    ),
)


def _has_column(tx: Any, table: str, column: str) -> bool:
    rows = tx.execute(f"PRAGMA table_info({table})").fetchall()
    return any(str(row[1]) == column for row in rows)


def _apply_m002(tx: Any) -> None:
    """补 7 列 + 3 索引；``ADD COLUMN`` 前做存在性守卫，重复执行幂等。

    表名 / 列名全部来自本模块的常量（无外部输入），不存在注入面。
    """
    for table, column, ddl in _M002_COLUMNS:
        if _has_column(tx, table, column):
            continue
        tx.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")
    for _name, statement in _M002_INDEXES:
        tx.execute(statement)


#: 顺序幂等迁移（只增不改）。
MIGRATIONS: tuple[Migration, ...] = (
    Migration(1, _M001_TABLES),
    Migration(2, apply=_apply_m002),
)


def current_version(db: "OpsDatabase") -> int:
    row = db.connection().execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row is not None else 0


def apply_migrations(db: "OpsDatabase") -> list[int]:
    """应用所有未执行迁移，返回本次应用的版本号列表。"""
    version = current_version(db)
    applied: list[int] = []
    for migration in sorted(MIGRATIONS, key=lambda m: m.version):
        if migration.version <= version:
            continue
        with db.with_tx() as tx:
            for statement in migration.statements:
                tx.execute(statement)
            if migration.apply is not None:
                migration.apply(tx)
            tx.execute(f"PRAGMA user_version = {int(migration.version)}")
        applied.append(migration.version)
    return applied

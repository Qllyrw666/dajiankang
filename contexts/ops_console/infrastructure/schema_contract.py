"""运维库 schema 契约：**唯一真源**（M001 + M002 的终版列集合与索引）。

用途：
- :data:`EXPECTED_SCHEMA` / :data:`EXPECTED_INDEXES` 是「库应当长什么样」的声明，
  迁移（``ops_migrations.py``）与契约测试（``tests/unit/test_ops_schema_contract.py``）
  都以本模块为准；
- :func:`diff_schema` / :func:`assert_schema` 供测试与运维自检使用：
  多一列、少一列、少一个索引、索引列顺序不对都会报出来（负向自检依赖它）。

字段语义、命名映射、枚举取值与保留策略见 ``contexts/ops_console/docs/schema.md``。
"""

from __future__ import annotations

from typing import Any, Mapping

__all__ = [
    "EXPECTED_INDEXES",
    "EXPECTED_SCHEMA",
    "METRICS_HOUR_INVARIANT",
    "RETENTION_DAYS",
    "actual_indexes",
    "actual_schema",
    "assert_schema",
    "diff_schema",
]

#: 表 → 列集合（终版 = M001 + M002）。
EXPECTED_SCHEMA: dict[str, frozenset[str]] = {
    "ops_users": frozenset(
        {
            "id", "username", "display_name", "role",
            "password_hash", "password_salt", "pwd_iterations",
            "must_change_password", "is_active", "failed_attempts",
            "locked_until", "last_login_at", "created_at", "updated_at", "created_by",
        }
    ),
    "ops_sessions": frozenset(
        {
            "jti", "user_id", "role", "created_at", "last_seen_at",
            "expires_at", "revoked_at", "ip", "ua",
        }
    ),
    "ops_api_tokens": frozenset(
        {
            "id", "user_id", "name", "token_sha256", "scope",
            "created_at", "expires_at", "revoked_at", "created_by", "last_used_at",
        }
    ),
    "ops_audit_log": frozenset(
        {
            "id", "ts", "actor_id", "actor_username", "auth_method",
            "action", "resource", "target", "before_json", "after_json",
            "reason", "ip", "ua", "request_id", "result", "role",
        }
    ),
    "ops_tasks": frozenset(
        {
            "id", "type", "lane", "status", "params_json", "idem_key",
            "created_by", "created_at", "started_at", "finished_at",
            "cancel_requested_at", "checkpoint", "error_code", "error_message",
            "result_json", "request_id", "progress",
        }
    ),
    "ops_task_events": frozenset({"id", "task_id", "seq", "ts", "level", "event", "detail_json"}),
    "ops_health_samples": frozenset({"id", "ts", "kg", "documents", "cache", "status", "latency_ms"}),
    "ops_metrics_hour": frozenset(
        {
            "hour", "ask_count", "ok_count", "error_count", "degraded_count",
            "p50_ms", "p95_ms", "cache_hit_count", "reliability_json", "source_json",
            "updated_at",
        }
    ),
    "ops_error_events": frozenset(
        {
            "id", "ts", "request_id", "code", "http_status", "query_type",
            "elapsed_ms", "stages_json", "sources_json", "reliability",
            "degraded", "degraded_reason", "error_type", "kind",
        }
    ),
    "ops_config_requests": frozenset(
        {
            "id", "key", "current_value", "requested_value", "reason",
            "requested_by", "requested_at", "applied_at", "applied_by",
            "status", "request_id", "applied_note",
        }
    ),
}

#: 索引名 → 索引列（顺序敏感）。
EXPECTED_INDEXES: dict[str, tuple[str, ...]] = {
    "idx_ops_sessions_user": ("user_id",),
    "idx_ops_sessions_expires": ("expires_at",),
    "idx_ops_audit_ts": ("ts",),
    "idx_ops_tasks_status": ("status",),
    "idx_ops_tasks_idem": ("idem_key", "created_at"),
    "idx_ops_tasks_request": ("request_id",),
    "idx_ops_health_ts": ("ts",),
    "idx_ops_error_ts": ("ts",),
    "idx_ops_error_rid": ("request_id",),
    "idx_ops_error_kind_ts": ("kind", "ts"),
    "idx_ops_config_key": ("key", "requested_at"),
}

#: ``ops_metrics_hour`` 口径（互斥）：ok + degraded + error = ask_count。
METRICS_HOUR_INVARIANT = "ok_count + degraded_count + error_count = ask_count"

#: 保留策略（天）；``None`` 表示方案未规定、暂不清理（待裁决）。
RETENTION_DAYS: dict[str, int | None] = {
    "runtime/logs/app.jsonl": 7,
    "ops_health_samples": 7,
    "ops_error_events": 30,
    "ops_metrics_hour": 90,
    "ops_audit_log": None,
    "ops_sessions": None,
    "ops_api_tokens": None,
    "ops_task_events": None,
}


def actual_schema(conn: Any) -> dict[str, set[str]]:
    """读库内实际表 → 列集合（排除 sqlite 内部表）。"""
    tables = [
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    ]
    out: dict[str, set[str]] = {}
    for table in sorted(tables):
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        out[table] = {str(row[1]) for row in rows}
    return out


def actual_indexes(conn: Any) -> dict[str, tuple[str, ...]]:
    """读库内实际用户索引 → 索引列（排除 UNIQUE 约束自带的 sqlite_autoindex_*）。"""
    names = [
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='index' AND name NOT LIKE 'sqlite_autoindex%'"
        ).fetchall()
    ]
    out: dict[str, tuple[str, ...]] = {}
    for name in sorted(names):
        rows = conn.execute(f"PRAGMA index_info({name})").fetchall()
        out[name] = tuple(str(row[2]) for row in rows)
    return out


def diff_schema(
    conn: Any,
    *,
    expected_schema: Mapping[str, frozenset[str]] | None = None,
    expected_indexes: Mapping[str, tuple[str, ...]] | None = None,
) -> list[str]:
    """返回 schema 差异列表；空列表表示与契约完全一致。"""
    schema = EXPECTED_SCHEMA if expected_schema is None else expected_schema
    indexes = EXPECTED_INDEXES if expected_indexes is None else expected_indexes
    problems: list[str] = []

    actual = actual_schema(conn)
    for table in sorted(set(schema) - set(actual)):
        problems.append(f"缺表: {table}")
    for table in sorted(set(actual) - set(schema)):
        problems.append(f"多余表: {table}")
    for table in sorted(set(schema) & set(actual)):
        missing = sorted(schema[table] - actual[table])
        extra = sorted(actual[table] - schema[table])
        if missing:
            problems.append(f"{table} 缺列: {', '.join(missing)}")
        if extra:
            problems.append(f"{table} 多余列: {', '.join(extra)}")

    actual_idx = actual_indexes(conn)
    for name in sorted(set(indexes) - set(actual_idx)):
        problems.append(f"缺索引: {name}")
    for name in sorted(set(actual_idx) - set(indexes)):
        problems.append(f"多余索引: {name}")
    for name in sorted(set(indexes) & set(actual_idx)):
        if tuple(indexes[name]) != tuple(actual_idx[name]):
            problems.append(
                f"索引列不符: {name} 期望={tuple(indexes[name])} 实际={actual_idx[name]}"
            )
    return problems


def assert_schema(conn: Any) -> None:
    """断言库结构与契约完全一致；不一致时抛 AssertionError（列出全部差异）。"""
    problems = diff_schema(conn)
    assert not problems, "运维库 schema 与契约不一致: " + "；".join(problems)

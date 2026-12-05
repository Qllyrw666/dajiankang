"""D3 运维库 schema 契约测试：列集合全等 + 索引存在 + user_version 单调 + 时间格式。

锁定（唯一真源 = ``contexts/ops_console/infrastructure/schema_contract.py``）：
- 10 张表的列集合与契约**全等**（多一列 / 少一列都红）；
- 11 个索引存在且列顺序正确；
- ``user_version`` 单调：只应用更高版本、重复执行幂等、遇到更高版本不回退；
- ``M001`` 未被修改（18 条语句、不含任何 M002 列）；
- 时间统一 ``now_iso()``（UTC ISO8601 毫秒 Z），且 ops_console 全域禁止裸
  ``datetime.now()`` / ``datetime.utcnow()``；
- ``contexts/ops_console/docs/schema.md`` 与契约不漂移（表名 / 列名 / 枚举 / 保留策略 / 指标口径）；
- **负向自检**：多一列、缺索引、索引列顺序不符、缺列（契约声明了库里没有的列）必须红。

全部落 pytest 临时目录，不动正式 ``runtime/ops.db``。
"""

from __future__ import annotations

import ast
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from config.settings import PROJECT_ROOT
from contexts.ops_console.domain.clock import ISO_MS_Z_PATTERN, now_iso
from contexts.ops_console.infrastructure import ops_migrations as mig
from contexts.ops_console.infrastructure import schema_contract as contract
from contexts.ops_console.infrastructure.sqlite_db import OpsDatabase

pytestmark = pytest.mark.unit

_OPS_ROOT = PROJECT_ROOT / "contexts" / "ops_console"
_SCHEMA_DOC = _OPS_ROOT / "docs" / "schema.md"

_M002_COLUMNS = {
    ("ops_api_tokens", "last_used_at"),
    ("ops_audit_log", "role"),
    ("ops_tasks", "request_id"),
    ("ops_tasks", "progress"),
    ("ops_metrics_hour", "ok_count"),
    ("ops_error_events", "kind"),
    ("ops_config_requests", "applied_note"),
}
_M002_INDEXES = {"idx_ops_sessions_expires", "idx_ops_tasks_request", "idx_ops_error_kind_ts"}


@pytest.fixture()
def db(tmp_path: Path) -> OpsDatabase:
    database = OpsDatabase(tmp_path / "ops.db")
    database.initialize()
    yield database
    database.close()


# ---------------- 列集合全等 ----------------


def test_columns_match_contract_exactly(db: OpsDatabase):
    actual = contract.actual_schema(db.connection())
    assert set(actual) == set(contract.EXPECTED_SCHEMA)
    for table, columns in contract.EXPECTED_SCHEMA.items():
        assert actual[table] == set(columns), f"{table} 列集合与契约不一致"


def test_assert_schema_passes_on_migrated_db(db: OpsDatabase):
    contract.assert_schema(db.connection())


def test_m002_columns_are_present(db: OpsDatabase):
    actual = contract.actual_schema(db.connection())
    for table, column in _M002_COLUMNS:
        assert column in actual[table], f"{table}.{column} 缺失（M002 未生效）"


def test_progress_and_ok_count_default_to_zero(db: OpsDatabase):
    with db.with_tx() as tx:
        tx.execute(
            "INSERT INTO ops_tasks (id, type, lane, status, params_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("t1", "ingest", "ingest", "queued", "{}", now_iso()),
        )
        tx.execute(
            "INSERT INTO ops_metrics_hour (hour, ask_count, updated_at) VALUES (?, ?, ?)",
            ("2026-12-05T14", 0, now_iso()),
        )
    task = db.connection().execute("SELECT progress FROM ops_tasks WHERE id = 't1'").fetchone()
    hour = db.connection().execute(
        "SELECT ok_count, error_count, degraded_count, ask_count FROM ops_metrics_hour"
    ).fetchone()
    assert int(task["progress"]) == 0
    assert int(hour["ok_count"]) == 0
    total = int(hour["ok_count"]) + int(hour["degraded_count"]) + int(hour["error_count"])
    assert total == int(hour["ask_count"])


# ---------------- 索引 ----------------


def test_indexes_exist_with_expected_columns(db: OpsDatabase):
    actual = contract.actual_indexes(db.connection())
    assert set(actual) == set(contract.EXPECTED_INDEXES)
    for name, columns in contract.EXPECTED_INDEXES.items():
        assert actual[name] == tuple(columns), f"索引 {name} 列不符"


def test_m002_indexes_are_present(db: OpsDatabase):
    actual = contract.actual_indexes(db.connection())
    assert _M002_INDEXES <= set(actual)


# ---------------- user_version 单调 ----------------


def test_fresh_db_applies_all_migrations_in_order(tmp_path: Path):
    database = OpsDatabase(tmp_path / "fresh.db")
    assert mig.current_version(database) == 0
    applied = mig.apply_migrations(database)
    assert applied == [1, 2]
    assert mig.current_version(database) == 2
    database.close()


def test_reapply_is_idempotent(db: OpsDatabase):
    assert mig.apply_migrations(db) == []
    assert mig.current_version(db) == 2
    contract.assert_schema(db.connection())


def test_m002_is_idempotent_when_version_rolled_back_to_1(db: OpsDatabase):
    """模拟「旧库只到 v1」：M001 不重跑，M002 的 ADD COLUMN 有存在性守卫，可重复执行。"""
    with db.with_tx() as tx:
        tx.execute("PRAGMA user_version = 1")
    assert mig.apply_migrations(db) == [2]
    assert mig.current_version(db) == 2
    contract.assert_schema(db.connection())


def test_version_never_downgrades(db: OpsDatabase):
    with db.with_tx() as tx:
        tx.execute("PRAGMA user_version = 5")
    assert mig.apply_migrations(db) == []
    assert mig.current_version(db) == 5


def test_migration_versions_are_strictly_increasing():
    versions = [m.version for m in mig.MIGRATIONS]
    assert versions == sorted(versions)
    assert len(set(versions)) == len(versions)
    assert versions[0] == 1 and versions[-1] == 2


# ---------------- M001 未被修改 ----------------


def test_m001_is_untouched():
    m001 = mig.MIGRATIONS[0]
    assert m001.version == 1
    assert m001.apply is None
    assert len(m001.statements) == 18
    assert not any("ADD COLUMN" in statement for statement in m001.statements)

    def _create_statement(table: str) -> str:
        for statement in m001.statements:
            if f"CREATE TABLE IF NOT EXISTS {table}" in statement:
                return statement
        raise AssertionError(f"M001 缺少 {table} 的建表语句")

    for table, column in _M002_COLUMNS:
        assert column not in _create_statement(table), (
            f"M001 的 {table} 不得包含 M002 列 {column}"
        )


def test_m002_declares_exactly_seven_columns_and_three_indexes():
    assert {(table, column) for table, column, _ddl in mig._M002_COLUMNS} == _M002_COLUMNS
    assert {name for name, _sql in mig._M002_INDEXES} == _M002_INDEXES


# ---------------- 时间格式 ----------------


def test_now_iso_is_utc_iso8601_milliseconds_z():
    value = now_iso()
    assert re.match(ISO_MS_Z_PATTERN, value), value
    assert value.endswith("Z")
    parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
    assert abs((datetime.now(timezone.utc) - parsed).total_seconds()) < 5


def test_now_iso_is_monotonic():
    first = now_iso()
    second = now_iso()
    assert second >= first


def test_ops_code_never_uses_naive_datetime_now():
    """AST 扫描：禁止无时区的 ``datetime.now()`` 与已废弃的 ``utcnow()``。

    ``datetime.now(timezone.utc)``（带参数）合法 —— ``clock.now_iso()`` 就是这么写的。
    """
    offenders: list[str] = []
    for path in sorted(_OPS_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if name == "utcnow" or (name == "now" and not node.args and not node.keywords):
                offenders.append(f"{path.relative_to(PROJECT_ROOT).as_posix()}:{node.lineno}")
    assert not offenders, f"禁止裸 datetime.now()/utcnow()：{offenders}"


# ---------------- 文档不漂移 ----------------


def test_schema_doc_covers_every_table_and_column():
    doc = _SCHEMA_DOC.read_text(encoding="utf-8")
    for table, columns in contract.EXPECTED_SCHEMA.items():
        assert table in doc, f"schema.md 缺表 {table}"
        for column in columns:
            assert column in doc, f"schema.md 缺列 {table}.{column}"


def test_schema_doc_states_metrics_invariant_and_retention():
    doc = _SCHEMA_DOC.read_text(encoding="utf-8")
    assert contract.METRICS_HOUR_INVARIANT in doc
    for target, days in contract.RETENTION_DAYS.items():
        assert target in doc, f"schema.md 缺保留策略对象 {target}"
        if days is not None:
            assert f"{days} 天" in doc


def test_schema_doc_lists_enums():
    doc = _SCHEMA_DOC.read_text(encoding="utf-8")
    for value in ("admin", "maintainer", "employee", "queued", "running", "interrupted"):
        assert value in doc
    for value in ("server_error", "timeout", "rate_limited", "degraded", "unhandled"):
        assert value in doc


# ---------------- 负向自检（必须红） ----------------


def test_extra_column_is_red(db: OpsDatabase):
    with db.with_tx() as tx:
        tx.execute("ALTER TABLE ops_users ADD COLUMN extra_col TEXT")
    problems = contract.diff_schema(db.connection())
    assert any("多余列" in problem and "extra_col" in problem for problem in problems), problems
    with pytest.raises(AssertionError, match="多余列"):
        contract.assert_schema(db.connection())


def test_missing_index_is_red(db: OpsDatabase):
    with db.with_tx() as tx:
        tx.execute("DROP INDEX idx_ops_error_kind_ts")
    problems = contract.diff_schema(db.connection())
    assert any("缺索引" in problem and "idx_ops_error_kind_ts" in problem for problem in problems)
    with pytest.raises(AssertionError, match="缺索引"):
        contract.assert_schema(db.connection())


def test_index_column_order_mismatch_is_red(db: OpsDatabase):
    with db.with_tx() as tx:
        tx.execute("DROP INDEX idx_ops_error_kind_ts")
        tx.execute("CREATE INDEX idx_ops_error_kind_ts ON ops_error_events(ts, kind)")
    problems = contract.diff_schema(db.connection())
    assert any("索引列不符" in problem for problem in problems), problems


def test_contract_column_missing_in_db_is_red(db: OpsDatabase):
    """契约声明了库里没有的列 → 报「缺列」（防止契约与迁移脱节）。"""
    expected = {**contract.EXPECTED_SCHEMA}
    expected["ops_users"] = frozenset(set(expected["ops_users"]) | {"ghost_column"})
    problems = contract.diff_schema(db.connection(), expected_schema=expected)
    assert any("缺列" in problem and "ghost_column" in problem for problem in problems)


def test_extra_table_is_red(db: OpsDatabase):
    with db.with_tx() as tx:
        tx.execute("CREATE TABLE ops_unexpected (id INTEGER PRIMARY KEY)")
    problems = contract.diff_schema(db.connection())
    assert any("多余表" in problem for problem in problems), problems

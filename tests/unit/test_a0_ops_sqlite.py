"""A0 运维库（``runtime/ops.db``）地基单测：PRAGMA、事务、迁移、并发与跨实现互斥锁。

锁定：
- 启动断言 journal_mode=WAL / busy_timeout=5000 / synchronous=NORMAL；
- 线程内连接（``threading.local`` + ``check_same_thread=True``），跨线程复用句柄必须报错；
- 写统一 ``with_tx()``（BEGIN IMMEDIATE）：提交 / 异常回滚；
- ``PRAGMA user_version`` + 顺序幂等迁移：10 张表齐备，重复执行不重复建、不回退版本；
- 并发冒烟：8 线程 × 200 次写，零 ``database is locked``；
- CLI 侧与运维侧入库锁实现**互斥**（共用同一 ``runtime/ingest.lock`` 路径语义）。

全部落 pytest 临时目录，不动正式 ``runtime/ops.db``。
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from contexts.ops_console.infrastructure.ops_migrations import (
    MIGRATIONS,
    apply_migrations,
    current_version,
)
from contexts.ops_console.infrastructure.sqlite_db import OpsDatabase

pytestmark = pytest.mark.unit

_EXPECTED_TABLES = {
    "ops_users",
    "ops_sessions",
    "ops_api_tokens",
    "ops_audit_log",
    "ops_tasks",
    "ops_task_events",
    "ops_health_samples",
    "ops_metrics_hour",
    "ops_error_events",
    "ops_config_requests",
}


@pytest.fixture()
def db(tmp_path: Path) -> OpsDatabase:
    database = OpsDatabase(tmp_path / "ops.db")
    database.initialize()
    yield database
    database.close()


def _tables(db: OpsDatabase) -> set[str]:
    rows = db.connection().execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()
    return {str(row["name"]) for row in rows}


# ---------------- PRAGMA / 启动断言 ----------------


def test_initialize_asserts_pragmas(db: OpsDatabase):
    snapshot = db.pragma_snapshot()
    assert str(snapshot["journal_mode"]).lower() == "wal"
    assert int(snapshot["busy_timeout"]) == 5000
    assert int(snapshot["synchronous"]) == 1  # NORMAL


def test_pragmas_are_applied_per_thread(tmp_path: Path):
    database = OpsDatabase(tmp_path / "ops.db")
    database.initialize()
    seen: dict[str, object] = {}

    def _worker() -> None:
        seen.update(database.pragma_snapshot())

    thread = threading.Thread(target=_worker)
    thread.start()
    thread.join()
    assert str(seen["journal_mode"]).lower() == "wal"
    assert int(seen["busy_timeout"]) == 5000
    database.close()


# ---------------- 线程内连接 ----------------


def test_connection_is_thread_local(db: OpsDatabase):
    main_conn = db.connection()
    other: list[sqlite3.Connection] = []

    def _worker() -> None:
        other.append(db.connection())

    thread = threading.Thread(target=_worker)
    thread.start()
    thread.join()
    assert other and other[0] is not main_conn
    # check_same_thread=True：跨线程使用同一句柄必须报错
    with pytest.raises(sqlite3.ProgrammingError):
        other[0].execute("SELECT 1")


# ---------------- 迁移 ----------------


def test_ten_tables_created_and_version_recorded(db: OpsDatabase):
    assert _EXPECTED_TABLES <= _tables(db)
    # D3：M001 建表 + M002 补列/索引，迁移后 user_version = 2
    assert current_version(db) == max(m.version for m in MIGRATIONS) == 2


def test_migrations_are_idempotent(db: OpsDatabase):
    before = current_version(db)
    assert apply_migrations(db) == []
    assert current_version(db) == before
    assert _EXPECTED_TABLES <= _tables(db)


def test_migrations_are_ordered_and_only_grow():
    versions = [m.version for m in MIGRATIONS]
    assert versions == sorted(versions)
    assert len(set(versions)) == len(versions)


# ---------------- 事务 ----------------


def test_with_tx_commits(db: OpsDatabase):
    with db.with_tx() as tx:
        tx.execute(
            "INSERT INTO ops_audit_log (ts, auth_method, action, resource) "
            "VALUES (?, ?, ?, ?)",
            ("2026-12-05T00:00:00", "cookie", "test", "ops"),
        )
    rows = db.connection().execute("SELECT COUNT(*) AS n FROM ops_audit_log").fetchone()
    assert int(rows["n"]) == 1


def test_with_tx_rolls_back_on_error(db: OpsDatabase):
    with pytest.raises(RuntimeError):
        with db.with_tx() as tx:
            tx.execute(
                "INSERT INTO ops_audit_log (ts, auth_method, action, resource) "
                "VALUES (?, ?, ?, ?)",
                ("2026-12-05T00:00:00", "cookie", "test", "ops"),
            )
            raise RuntimeError("boom")
    rows = db.connection().execute("SELECT COUNT(*) AS n FROM ops_audit_log").fetchone()
    assert int(rows["n"]) == 0


def test_task_events_seq_is_unique_per_task(db: OpsDatabase):
    with db.with_tx() as tx:
        tx.execute(
            "INSERT INTO ops_task_events (task_id, seq, ts, event) VALUES (?, ?, ?, ?)",
            ("t1", 1, "2026-12-05T00:00:00", "queued"),
        )
    with pytest.raises(sqlite3.IntegrityError):
        with db.with_tx() as tx:
            tx.execute(
                "INSERT INTO ops_task_events (task_id, seq, ts, event) VALUES (?, ?, ?, ?)",
                ("t1", 1, "2026-12-05T00:00:01", "duplicate"),
            )


# ---------------- 并发冒烟：8 线程 × 200 次写 ----------------


def test_concurrent_writes_never_report_database_locked(db: OpsDatabase):
    threads = 8
    per_thread = 200
    errors: list[str] = []
    barrier = threading.Barrier(threads)

    def _worker(worker_id: int) -> None:
        barrier.wait()
        try:
            for i in range(per_thread):
                with db.with_tx() as tx:
                    tx.execute(
                        "INSERT INTO ops_audit_log "
                        "(ts, auth_method, action, resource, target) "
                        "VALUES (?, ?, ?, ?, ?)",
                        ("2026-12-05T00:00:00", "cookie", "smoke", "ops", f"{worker_id}-{i}"),
                    )
        except Exception as exc:  # noqa: BLE001 - 冒烟测试要收集全部失败原因
            errors.append(f"{type(exc).__name__}: {exc}")

    workers = [threading.Thread(target=_worker, args=(i,)) for i in range(threads)]
    for thread in workers:
        thread.start()
    for thread in workers:
        thread.join()

    assert not errors, f"并发写出现错误: {errors[:3]}"
    assert not any("database is locked" in message for message in errors)
    rows = db.connection().execute("SELECT COUNT(*) AS n FROM ops_audit_log").fetchone()
    assert int(rows["n"]) == threads * per_thread


# ---------------- 跨实现入库锁互斥 ----------------


def test_cli_and_ops_locks_exclude_each_other(tmp_path: Path):
    from contexts.medical_qa.infrastructure.ingest_lock import (
        IngestBusyError as CliBusyError,
        acquire_ingest_lock as cli_acquire,
    )
    from contexts.ops_console.infrastructure.ingest_lock import (
        IngestBusyError as OpsBusyError,
        acquire_ingest_lock as ops_acquire,
    )

    lock_path = tmp_path / "ingest.lock"
    with cli_acquire(lock_path):
        with pytest.raises(OpsBusyError):
            with ops_acquire(lock_path):
                pytest.fail("CLI 持锁时运维侧不得获取成功")
    with ops_acquire(lock_path):
        with pytest.raises(CliBusyError):
            with cli_acquire(lock_path):
                pytest.fail("运维侧持锁时 CLI 不得获取成功")

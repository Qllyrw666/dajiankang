"""运维库（``runtime/ops.db``）SQLite 地基：连接、PRAGMA、事务与启动断言。

设计约束（方案 A0-5）：
- **线程内连接**：``threading.local`` + ``check_same_thread=True``，每线程一条连接，
  绝不跨线程共享句柄；
- **WAL + busy_timeout=5000 + synchronous=NORMAL**：读写不互斥，写冲突最多等 5s；
- 写操作统一走 :meth:`OpsDatabase.with_tx`（``BEGIN IMMEDIATE``），
  账号 / 会话 / 任务 / 审计 / 配置四类写操作**不得**绕过它；
- :meth:`OpsDatabase.initialize` 在启动期断言 PRAGMA 生效并跑幂等迁移。

分层：infrastructure 只依赖 ``config`` 与标准库，不 import application / interfaces。
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from config.logging_config import get_logger

logger = get_logger(__name__)

__all__ = ["BUSY_TIMEOUT_MS", "OpsDatabase"]

#: 写冲突最长等待（毫秒）；超出即抛 ``database is locked``。
BUSY_TIMEOUT_MS = 5000


class OpsDatabase:
    """``runtime/ops.db`` 的连接与事务门面。"""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)
        self._local = threading.local()

    @property
    def path(self) -> Path:
        return self._path

    def connection(self) -> sqlite3.Connection:
        """取当前线程的连接（首次调用时创建并设置 PRAGMA）。"""
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(
                str(self._path),
                # 线程内连接：句柄不跨线程，check_same_thread 保持 True 以暴露误用
                check_same_thread=True,
                # autocommit：事务边界完全由 with_tx() 的 BEGIN IMMEDIATE 控制
                isolation_level=None,
                timeout=BUSY_TIMEOUT_MS / 1000.0,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return conn

    def pragma_snapshot(self) -> dict[str, Any]:
        conn = self.connection()
        out: dict[str, Any] = {}
        for name in ("journal_mode", "busy_timeout", "synchronous"):
            row = conn.execute(f"PRAGMA {name}").fetchone()
            out[name] = row[0] if row is not None else None
        return out

    def assert_pragmas(self) -> dict[str, Any]:
        """启动断言：WAL / busy_timeout=5000 / synchronous=NORMAL 必须真实生效。"""
        got = self.pragma_snapshot()
        assert str(got["journal_mode"]).lower() == "wal", f"journal_mode 不是 WAL: {got}"
        assert int(got["busy_timeout"]) == BUSY_TIMEOUT_MS, f"busy_timeout 不是 5000: {got}"
        # SQLite 返回 synchronous 的数值：0=OFF 1=NORMAL 2=FULL 3=EXTRA
        assert int(got["synchronous"]) == 1, f"synchronous 不是 NORMAL: {got}"
        return got

    @contextmanager
    def with_tx(self) -> Iterator[sqlite3.Connection]:
        """唯一写入口：``BEGIN IMMEDIATE`` → 提交 / 回滚。

        ``IMMEDIATE`` 在事务开始时就拿写锁，避免「先读后写」升级锁时才发现冲突
        而无法在 busy_timeout 内重试。
        """
        conn = self.connection()
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:  # pragma: no cover - 连接已断开
                logger.warning("运维库事务回滚失败")
            raise
        else:
            conn.execute("COMMIT")

    def initialize(self) -> dict[str, Any]:
        """启动：建连接 → 断言 PRAGMA → 跑幂等迁移；返回 PRAGMA 快照。"""
        snapshot = self.assert_pragmas()
        from contexts.ops_console.infrastructure.ops_migrations import apply_migrations

        applied = apply_migrations(self)
        if applied:
            logger.info("运维库迁移已应用: %s", ", ".join(str(v) for v in applied))
        return snapshot

    def close(self) -> None:
        """关闭当前线程的连接（幂等）。"""
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:  # pragma: no cover
                logger.debug("运维库连接关闭失败（忽略）")
            self._local.conn = None

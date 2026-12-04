"""P0 会话记忆的 SQLite 适配器（懒建库、WAL、线程本地连接、惰性过期）。

设计约束（docs/多轮会话记忆方案.md v3 §11 S1~S6）：
- S1 懒建库：首次访问才 ``mkdir`` + ``CREATE TABLE IF NOT EXISTS``，不阻塞启动；
- S2 单文件三表：sessions / turns / working_memory，``(session_id, seq)`` 主键；
- S3 并发：``check_same_thread=False`` + **每线程独立连接**（``threading.local``），
  写事务用 ``BEGIN IMMEDIATE`` 串行化，seq 在事务内取，冲突重试一次；
- S4 失败即放弃：``busy_timeout`` 400ms，写入/清理异常只记 debug，绝不上抛；
- S5 容量：每会话最多 ``max_turns`` 轮，超限裁剪；全局会话数上限按最旧淘汰（节流）；
- S6 惰性过期：``load`` 读到过期会话→返回空上下文，再尝试删除（删除失败吞掉，
  且**不影响已读到的历史**，见 C3）。
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from pathlib import Path

from contexts.medical_qa.application.conversation import (
    ConversationContext,
    ConversationTurn,
    entity_from_payload,
)
from contexts.medical_qa.domain.value_objects import HealthEntity

__all__ = ["SqliteConversationMemory"]

logger = logging.getLogger(__name__)

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS sessions (
        session_id   TEXT PRIMARY KEY,
        created_at   REAL NOT NULL,
        updated_at   REAL NOT NULL,
        turn_count   INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS turns (
        session_id          TEXT NOT NULL,
        seq                 INTEGER NOT NULL,
        question            TEXT NOT NULL,
        standalone_question TEXT NOT NULL DEFAULT '',
        answer              TEXT NOT NULL DEFAULT '',
        status              TEXT NOT NULL DEFAULT '',
        intent_json         TEXT NOT NULL DEFAULT '{}',
        entities_json       TEXT NOT NULL DEFAULT '[]',
        created_at          REAL NOT NULL,
        PRIMARY KEY (session_id, seq)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS working_memory (
        session_id TEXT NOT NULL,
        key        TEXT NOT NULL,
        value_json TEXT NOT NULL,
        updated_at REAL NOT NULL,
        PRIMARY KEY (session_id, key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_sessions_updated ON sessions(updated_at)",
)


class SqliteConversationMemory:
    """``ConversationMemoryPort`` 的 SQLite 实现（单进程；多 worker 见 v3 §11）。"""

    def __init__(
        self,
        path: str | Path,
        *,
        max_turns: int = 50,
        max_sessions: int = 10000,
        ttl_seconds: float = 1800.0,
        busy_timeout_ms: int = 400,
        cleanup_every_writes: int = 50,
        cleanup_interval_seconds: float = 60.0,
    ) -> None:
        self._path = Path(path)
        self._max_turns = max(1, int(max_turns))
        self._max_sessions = max(1, int(max_sessions))
        self._ttl_seconds = float(ttl_seconds)
        self._busy_timeout_ms = max(1, int(busy_timeout_ms))
        self._cleanup_every_writes = max(1, int(cleanup_every_writes))
        self._cleanup_interval_seconds = max(0.0, float(cleanup_interval_seconds))

        self._local = threading.local()
        self._lock = threading.Lock()
        self._conns: list[sqlite3.Connection] = []
        self._schema_ready = False
        self._write_count = 0
        self._last_cleanup = 0.0

    # ---------------- 连接管理 ----------------

    def _connect(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            return conn

        self._path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self._path),
            timeout=self._busy_timeout_ms / 1000.0,
            check_same_thread=False,
            isolation_level=None,  # 显式事务：BEGIN IMMEDIATE / COMMIT
        )
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={self._busy_timeout_ms}")
        conn.execute("PRAGMA synchronous=NORMAL")
        # journal_mode 切换需要写锁；并发首连时可能被占用——已是 WAL 时失败无副作用
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError:
            logger.debug("WAL 切换被占用，沿用当前日志模式")

        # 建表只在进程内做一次，且与写事务互斥（否则多线程首连会互相抢写锁）
        with self._lock:
            self._conns.append(conn)
            if not self._schema_ready:
                for statement in _SCHEMA:
                    conn.execute(statement)
                self._schema_ready = True
        self._local.conn = conn
        return conn

    def _transaction(self, conn: sqlite3.Connection):
        """``BEGIN IMMEDIATE`` 上下文：写事务串行化，异常回滚。"""

        class _Tx:
            def __enter__(self_inner):
                conn.execute("BEGIN IMMEDIATE")
                return conn

            def __exit__(self_inner, exc_type, exc, tb):
                if exc_type is None:
                    conn.execute("COMMIT")
                else:
                    try:
                        conn.execute("ROLLBACK")
                    except sqlite3.Error:  # pragma: no cover - 回滚本身失败
                        pass
                return False

        return _Tx()

    # ---------------- 读 ----------------

    def load(self, session_id: str, limit: int = 3) -> ConversationContext:
        if not session_id:
            return ConversationContext()
        try:
            conn = self._connect()
            row = conn.execute(
                "SELECT updated_at FROM sessions WHERE session_id=?", (session_id,)
            ).fetchone()
            if row is None:
                return ConversationContext()

            if self._ttl_seconds > 0 and time.time() - float(row["updated_at"]) > self._ttl_seconds:
                # S6：先返回空，再尝试删除；删除失败吞掉（只读库也不能影响读取结果）
                self._safe_clear(session_id)
                return ConversationContext()

            limit = max(1, int(limit))
            rows = conn.execute(
                "SELECT question, standalone_question, answer, status, intent_json,"
                " entities_json, created_at FROM turns WHERE session_id=?"
                " ORDER BY seq DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
            turns = tuple(self._to_turn(r) for r in reversed(rows))

            working: dict = {}
            for wm in conn.execute(
                "SELECT key, value_json FROM working_memory WHERE session_id=?", (session_id,)
            ):
                try:
                    working[str(wm["key"])] = json.loads(wm["value_json"])
                except (TypeError, ValueError):
                    logger.debug("工作记忆 JSON 损坏，忽略该槽位")
            subject = entity_from_payload(working.get("subject"))
            last_intent = working.get("last_intent")
            if not isinstance(last_intent, dict):
                last_intent = None
            # S6/A12：读路径也做一次**节流**惰性清理；必须在拿到数据之后进行，
            # 且清理异常吞掉——只读库/文件占用时仍要返回已读到的历史（C3）。
            self._maybe_cleanup(conn, is_write=False)
            return ConversationContext(turns=turns, subject=subject, last_intent=last_intent)
        except Exception as exc:  # noqa: BLE001 - 记忆故障必须降级为空
            logger.debug("会话记忆读取失败，按无记忆处理: %s", type(exc).__name__)
            return ConversationContext()

    # ---------------- 写 ----------------

    def append_turn(self, session_id: str, turn: ConversationTurn) -> None:
        if not session_id:
            return
        for attempt in (0, 1, 2):
            try:
                conn = self._connect()
                now = float(turn.created_at or time.time())
                with self._transaction(conn):
                    conn.execute(
                        "INSERT INTO sessions(session_id, created_at, updated_at, turn_count)"
                        " VALUES(?, ?, ?, 1)"
                        " ON CONFLICT(session_id) DO UPDATE SET"
                        " updated_at=excluded.updated_at, turn_count=sessions.turn_count+1",
                        (session_id, now, now),
                    )
                    row = conn.execute(
                        "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM turns WHERE session_id=?",
                        (session_id,),
                    ).fetchone()
                    seq = int(row["next_seq"])
                    conn.execute(
                        "INSERT INTO turns(session_id, seq, question, standalone_question, answer,"
                        " status, intent_json, entities_json, created_at)"
                        " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            session_id,
                            seq,
                            turn.question,
                            turn.standalone_question,
                            turn.answer,
                            turn.status,
                            json.dumps(turn.intent, ensure_ascii=False),
                            json.dumps(
                                [
                                    {"name": e.name, "type": e.type.value}
                                    for e in turn.entities
                                    if e.is_identified
                                ],
                                ensure_ascii=False,
                            ),
                            now,
                        ),
                    )
                    conn.execute(
                        "DELETE FROM turns WHERE session_id=? AND seq<=?",
                        (session_id, seq - self._max_turns),
                    )
                self._maybe_cleanup(conn)
                return
            except sqlite3.IntegrityError:
                if attempt < 2:
                    time.sleep(0.01)
                    continue  # 同会话并发写：重试（seq 冲突）
                logger.debug("会话记忆写入冲突，已放弃本轮")
            except sqlite3.OperationalError as exc:
                # 多线程争用写锁：BEGIN IMMEDIATE 已等满 busy_timeout，再短重试两次
                if attempt < 2 and ("locked" in str(exc) or "busy" in str(exc)):
                    time.sleep(0.02)
                    continue
                logger.debug("会话记忆写入失败，已放弃本轮: %s", type(exc).__name__)
                return
            except Exception as exc:  # noqa: BLE001 - 记忆写失败不影响问答
                logger.debug("会话记忆写入失败，已放弃本轮: %s", type(exc).__name__)
                return

    def update_working(
        self,
        session_id: str,
        subject: HealthEntity | None,
        last_intent: dict | None,
    ) -> None:
        if not session_id:
            return
        payloads: dict[str, dict] = {}
        if subject is not None and subject.is_identified and subject.name:
            payloads["subject"] = {"name": subject.name, "type": subject.type.value}
        if isinstance(last_intent, dict) and last_intent:
            payloads["last_intent"] = last_intent
        if not payloads:
            return
        try:
            conn = self._connect()
            now = time.time()
            with self._transaction(conn):
                conn.execute(
                    "INSERT INTO sessions(session_id, created_at, updated_at, turn_count)"
                    " VALUES(?, ?, ?, 0)"
                    " ON CONFLICT(session_id) DO UPDATE SET updated_at=excluded.updated_at",
                    (session_id, now, now),
                )
                for key, value in payloads.items():
                    conn.execute(
                        "INSERT INTO working_memory(session_id, key, value_json, updated_at)"
                        " VALUES(?, ?, ?, ?)"
                        " ON CONFLICT(session_id, key) DO UPDATE SET"
                        " value_json=excluded.value_json, updated_at=excluded.updated_at",
                        (session_id, key, json.dumps(value, ensure_ascii=False), now),
                    )
        except Exception as exc:  # noqa: BLE001
            logger.debug("工作记忆写入失败: %s", type(exc).__name__)

    def clear(self, session_id: str) -> None:
        if not session_id:
            return
        conn = self._connect()
        with self._transaction(conn):
            self._delete_session(conn, session_id)

    def ping(self) -> bool:
        try:
            conn = self._connect()
            conn.execute("SELECT 1").fetchone()
            return True
        except Exception:  # noqa: BLE001
            return False

    def close(self) -> None:
        with self._lock:
            conns, self._conns = self._conns, []
        for conn in conns:
            try:
                conn.close()
            except Exception:  # noqa: BLE001 - 关闭阶段不再制造新问题
                pass
        self._local = threading.local()

    # ---------------- 内部 ----------------

    @staticmethod
    def _delete_session(conn: sqlite3.Connection, session_id: str) -> None:
        conn.execute("DELETE FROM turns WHERE session_id=?", (session_id,))
        conn.execute("DELETE FROM working_memory WHERE session_id=?", (session_id,))
        conn.execute("DELETE FROM sessions WHERE session_id=?", (session_id,))

    def _safe_clear(self, session_id: str) -> None:
        try:
            self.clear(session_id)
        except Exception as exc:  # noqa: BLE001 - 只读库/文件占用时不阻断读取
            logger.debug("过期会话清理失败（忽略）: %s", type(exc).__name__)

    @staticmethod
    def _to_turn(row: sqlite3.Row) -> ConversationTurn:
        try:
            intent = json.loads(row["intent_json"] or "{}")
        except (TypeError, ValueError):
            intent = {}
        try:
            raw_entities = json.loads(row["entities_json"] or "[]")
        except (TypeError, ValueError):
            raw_entities = []
        entities = tuple(
            entity
            for entity in (entity_from_payload(item) for item in raw_entities)
            if entity is not None
        )
        return ConversationTurn(
            question=str(row["question"]),
            standalone_question=str(row["standalone_question"] or ""),
            answer=str(row["answer"] or ""),
            status=str(row["status"] or ""),
            intent=intent if isinstance(intent, dict) else {},
            entities=entities,
            created_at=float(row["created_at"] or 0.0),
        )

    def _maybe_cleanup(self, conn: sqlite3.Connection, *, is_write: bool = True) -> None:
        if is_write:
            self._write_count += 1
        now = time.time()
        due = self._write_count % self._cleanup_every_writes == 0 or (
            self._cleanup_interval_seconds > 0
            and now - self._last_cleanup >= self._cleanup_interval_seconds
        )
        if not due:
            return
        self._last_cleanup = now
        try:
            with self._transaction(conn):
                if self._ttl_seconds > 0:
                    expired = [
                        r["session_id"]
                        for r in conn.execute(
                            "SELECT session_id FROM sessions WHERE updated_at < ? LIMIT 200",
                            (now - self._ttl_seconds,),
                        )
                    ]
                    for session_id in expired:
                        self._delete_session(conn, session_id)
                row = conn.execute("SELECT COUNT(*) AS c FROM sessions").fetchone()
                excess = int(row["c"]) - self._max_sessions
                if excess > 0:
                    victims = [
                        r["session_id"]
                        for r in conn.execute(
                            "SELECT session_id FROM sessions ORDER BY updated_at ASC LIMIT ?",
                            (excess,),
                        )
                    ]
                    for session_id in victims:
                        self._delete_session(conn, session_id)
        except Exception as exc:  # noqa: BLE001 - 清理失败不影响主流程
            logger.debug("会话记忆清理失败（忽略）: %s", type(exc).__name__)

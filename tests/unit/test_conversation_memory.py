"""P0 §11 SQLite 会话记忆：S1~S6 的实现契约（真实文件，不用 :memory:）。

重点：
- 并发写 seq 不冲突（B7：线程本地连接 + BEGIN IMMEDIATE + 重试）；
- 惰性过期的删除失败**不能**吞掉已读到的历史（A12 / C3）；
- 容量上限按最旧淘汰、单会话轮数裁剪、损坏 JSON 不炸；
- 文件不可写时 ``load`` 降级为空、``append_turn`` 静默（记忆可丢，问答不能挂）。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time

import pytest

from contexts.medical_qa.application.conversation import ConversationTurn
from contexts.medical_qa.domain.enums import EntityType
from contexts.medical_qa.domain.value_objects import HealthEntity
from contexts.medical_qa.infrastructure.conversation_memory import SqliteConversationMemory

pytestmark = pytest.mark.unit

SID = "session-0001"


def _turn(question: str, answer: str = "答", status: str = "ok") -> ConversationTurn:
    return ConversationTurn(
        question=question,
        standalone_question=question,
        answer=answer,
        status=status,
        intent={"query_type": "disease_desc", "confidence": 0.9},
        entities=(HealthEntity("高血压", EntityType.DISEASE),),
    )


@pytest.fixture()
def memory(tmp_path) -> SqliteConversationMemory:
    store = SqliteConversationMemory(
        tmp_path / "conversation.db",
        max_turns=50,
        max_sessions=100,
        ttl_seconds=1800,
    )
    yield store
    store.close()


# ---------------- S1/S2：懒建库与往返 ----------------


def test_database_file_is_created_lazily(tmp_path) -> None:
    path = tmp_path / "nested" / "conversation.db"
    store = SqliteConversationMemory(path)
    assert not path.exists(), "构造适配器不应触碰磁盘"
    store.load(SID)
    assert path.exists(), "首次访问才建库"
    store.close()


def test_append_and_load_roundtrip(memory) -> None:
    memory.append_turn(SID, _turn("高血压不能吃什么？"))
    memory.append_turn(SID, _turn("那糖尿病呢？", status="insufficient_evidence"))
    memory.update_working(
        SID,
        HealthEntity("糖尿病", EntityType.DISEASE),
        {"query_type": "disease_avoid_food", "confidence": 0.9},
    )

    context = memory.load(SID, limit=3)
    assert [t.question for t in context.turns] == ["高血压不能吃什么？", "那糖尿病呢？"]
    assert context.turns[-1].status == "insufficient_evidence"
    assert context.turns[0].entities[0].name == "高血压"
    assert context.subject is not None and context.subject.name == "糖尿病"
    assert context.last_intent is not None
    assert context.last_intent["query_type"] == "disease_avoid_food"


def test_unknown_session_returns_empty(memory) -> None:
    assert memory.load("no-such-session").is_empty is True
    assert memory.load("").is_empty is True


def test_load_limit_returns_latest_turns_in_order(memory) -> None:
    for i in range(5):
        memory.append_turn(SID, _turn(f"问题{i}"))
    context = memory.load(SID, limit=2)
    assert [t.question for t in context.turns] == ["问题3", "问题4"]


# ---------------- S5：裁剪与容量 ----------------


def test_turns_are_trimmed_to_max(tmp_path) -> None:
    store = SqliteConversationMemory(tmp_path / "c.db", max_turns=3)
    for i in range(5):
        store.append_turn(SID, _turn(f"问题{i}"))
    context = store.load(SID, limit=10)
    assert [t.question for t in context.turns] == ["问题2", "问题3", "问题4"]
    store.close()


def test_oldest_sessions_are_evicted(tmp_path) -> None:
    store = SqliteConversationMemory(
        tmp_path / "c.db",
        max_sessions=1,
        cleanup_every_writes=1,
        cleanup_interval_seconds=0.0,
    )
    store.append_turn("session-old", _turn("旧"))
    store.append_turn("session-new", _turn("新"))
    assert store.load("session-old").is_empty is True
    assert [t.question for t in store.load("session-new").turns] == ["新"]
    store.close()


# ---------------- S6 / A12：惰性过期，删除失败不影响已读数据 ----------------


def test_expired_session_is_lazily_dropped(tmp_path) -> None:
    path = tmp_path / "c.db"
    store = SqliteConversationMemory(path, ttl_seconds=60)
    store.append_turn(SID, _turn("旧问题"))
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE sessions SET updated_at = updated_at - 3600 WHERE session_id=?", (SID,))
    assert store.load(SID).is_empty is True
    with sqlite3.connect(path) as conn:
        left = conn.execute("SELECT COUNT(*) FROM turns WHERE session_id=?", (SID,)).fetchone()[0]
    assert left == 0, "过期会话应被顺手清掉"
    store.close()


def test_cleanup_failure_still_returns_history(tmp_path, monkeypatch) -> None:
    """A12：recall 期间删除抛异常（只读库）时，已读到的历史必须照常返回。"""
    store = SqliteConversationMemory(
        tmp_path / "c.db", cleanup_every_writes=1, cleanup_interval_seconds=0.0
    )
    store.append_turn(SID, _turn("高血压不能吃什么？"))
    store.append_turn("session-other", _turn("别的会话"))

    def boom(session_id: str) -> None:
        raise sqlite3.OperationalError("attempt to write a readonly database")

    monkeypatch.setattr(store, "_safe_clear", boom)
    monkeypatch.setattr(store, "_delete_session", staticmethod(lambda conn, sid: boom(sid)))

    context = store.load(SID)
    assert [t.question for t in context.turns] == ["高血压不能吃什么？"]
    store.close()


def test_corrupted_json_is_tolerated(tmp_path) -> None:
    path = tmp_path / "c.db"
    store = SqliteConversationMemory(path)
    store.append_turn(SID, _turn("问题"))
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE turns SET intent_json='{bad', entities_json='[bad' WHERE session_id=?", (SID,))
        conn.execute(
            "INSERT INTO working_memory(session_id, key, value_json, updated_at)"
            " VALUES(?, 'subject', '{bad', 0)",
            (SID,),
        )
    context = store.load(SID)
    assert len(context.turns) == 1
    assert context.turns[0].intent == {}
    assert context.turns[0].entities == ()
    assert context.subject is None
    store.close()


# ---------------- S3/S4：并发与故障 ----------------


def test_concurrent_appends_do_not_collide(tmp_path) -> None:
    store = SqliteConversationMemory(tmp_path / "c.db", max_turns=100)
    errors: list[BaseException] = []

    def worker(prefix: str) -> None:
        try:
            for i in range(10):
                store.append_turn(SID, _turn(f"{prefix}-{i}"))
        except BaseException as exc:  # noqa: BLE001 - 测试需要捕获一切
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(p,)) for p in ("a", "b")]
    started = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    elapsed = time.monotonic() - started

    assert errors == []
    assert elapsed < 10.0, f"20 次并发写耗时 {elapsed:.2f}s，超过 busy_timeout 预算"
    with sqlite3.connect(tmp_path / "c.db") as conn:
        seqs = [r[0] for r in conn.execute("SELECT seq FROM turns WHERE session_id=? ORDER BY seq", (SID,))]
    assert seqs == list(range(1, 21)), "20 条写入必须拿到 1..20 且无重复"
    store.close()


def test_unwritable_path_degrades_silently(tmp_path) -> None:
    """S4/A4：库打不开时 load 返回空、append 不抛（记忆可丢，问答不能挂）。"""
    store = SqliteConversationMemory(tmp_path)  # 传目录当库文件 → 打不开
    assert store.load(SID).is_empty is True
    store.append_turn(SID, _turn("问题"))  # 不抛
    assert store.ping() is False
    store.close()


def test_ping_true_on_healthy_store(memory) -> None:
    assert memory.ping() is True


def test_clear_removes_all_rows(memory, tmp_path) -> None:
    memory.append_turn(SID, _turn("问题"))
    memory.update_working(SID, HealthEntity("高血压", EntityType.DISEASE), {"query_type": "disease_desc"})
    memory.clear(SID)
    assert memory.load(SID).is_empty is True
    assert memory.clear(SID) is None, "clear 必须幂等"


def test_turn_json_is_human_readable(tmp_path) -> None:
    """落库内容应是可读 JSON（排障时不用反序列化二进制）。"""
    path = tmp_path / "c.db"
    store = SqliteConversationMemory(path)
    store.append_turn(SID, _turn("问题"))
    with sqlite3.connect(path) as conn:
        raw = conn.execute("SELECT intent_json FROM turns WHERE session_id=?", (SID,)).fetchone()[0]
    assert json.loads(raw)["query_type"] == "disease_desc"
    store.close()

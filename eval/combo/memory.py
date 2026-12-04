"""离线多轮记忆替身（W1）：实现 ``ConversationMemoryPort``，不碰 sqlite。

为什么需要它：``build_dependencies`` 只在 ``enable_conversation_memory`` 打开时
装配 ``SqliteConversationMemory``，而组合会话/叠加用例需要**确定性、可重置**的
记忆；用 sqlite 会让用例之间互相污染，且 CI 需要写文件。

语义与 sqlite 实现保持同构（``load`` 返回旧→新的最近 N 轮 + 工作记忆）；
故障语义也一致：任何异常都不得向上抛，调用方按"空上下文"处理。
"""

from __future__ import annotations

from contexts.medical_qa.application.conversation import (
    ConversationContext,
    ConversationTurn,
)
from contexts.medical_qa.domain.value_objects import HealthEntity

__all__ = ["InMemoryMemory"]


class InMemoryMemory:
    """进程内会话记忆；``reset()`` 用于用例间隔离。"""

    def __init__(self, *, max_turns: int = 50, limit: int = 3) -> None:
        self.max_turns = max(1, int(max_turns))
        self.limit = max(1, int(limit))
        self._turns: dict[str, list[ConversationTurn]] = {}
        self._working: dict[str, dict[str, object]] = {}
        self.fail = False

    # --- ConversationMemoryPort ---
    def load(self, session_id: str, limit: int = 3) -> ConversationContext:
        if self.fail:
            return ConversationContext()
        turns = list(self._turns.get(session_id, ()))[-max(1, int(limit or self.limit)):]
        working = self._working.get(session_id) or {}
        subject = working.get("subject")
        last_intent = working.get("last_intent")
        return ConversationContext(
            turns=tuple(turns),
            subject=subject if isinstance(subject, HealthEntity) else None,
            last_intent=last_intent if isinstance(last_intent, dict) else None,
        )

    def append_turn(self, session_id: str, turn: ConversationTurn) -> None:
        if self.fail:
            return
        bucket = self._turns.setdefault(str(session_id), [])
        bucket.append(turn)
        if len(bucket) > self.max_turns:
            del bucket[: len(bucket) - self.max_turns]

    def update_working(
        self,
        session_id: str,
        subject: HealthEntity | None,
        last_intent: dict | None,
    ) -> None:
        if self.fail:
            return
        working = self._working.setdefault(str(session_id), {})
        if subject is not None:
            working["subject"] = subject
        if last_intent:
            working["last_intent"] = last_intent

    def clear(self, session_id: str) -> None:
        self._turns.pop(str(session_id), None)
        self._working.pop(str(session_id), None)

    def ping(self) -> bool:
        return not self.fail

    # --- 测试辅助 ---
    def reset(self) -> None:
        self._turns.clear()
        self._working.clear()
        self.fail = False

    def sessions(self) -> tuple[str, ...]:
        return tuple(sorted(self._turns))

    def turns_of(self, session_id: str) -> tuple[ConversationTurn, ...]:
        return tuple(self._turns.get(str(session_id), ()))

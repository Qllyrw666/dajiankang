"""A1 测试支撑：构建「问答 + 运维控制台」完整应用，并灌入测试账号。

- ``build_ops_app``：``create_app()`` + ``mount_ops()``（临时 ops.db，不碰 runtime/ops.db）；
- ``seed_user``：用真实 PBKDF2 派生写入账号（与生产同一条路径）；
- ``StubService``：问答替身（不连 Neo4j / Milvus / LLM）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from config.settings import Settings
from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.domain.enums import ReliabilityLevel
from contexts.medical_qa.interfaces.app import create_app
from contexts.ops_console.composition import OpsContext, mount_ops
from contexts.ops_console.domain.clock import now_iso
from contexts.ops_console.domain.policy import PBKDF2_ITERATIONS
from contexts.ops_console.infrastructure.passwords import Pbkdf2PasswordHasher
from contexts.ops_console.infrastructure.unit_of_work import OpsUnitOfWork

__all__ = ["ORIGIN", "StubService", "build_ops_app", "seed_user"]

#: TestClient 的 base_url 是 http://testserver
ORIGIN = "http://testserver"


class StubService:
    """最小问答替身。"""

    def __init__(self, answer: Answer | None = None) -> None:
        self._answer = answer or Answer.success("替身回答。", reliability=ReliabilityLevel.SUPPORTED)
        self.ask_count = 0

    def ask(self, question: str) -> Answer:
        self.ask_count += 1
        return self._answer

    def health(self) -> dict[str, bool]:
        return {"knowledge_graph": True, "documents": True, "llm": True, "cache": False}


def build_ops_app(
    tmp_path: Path,
    *,
    settings: Settings | None = None,
    service: Any | None = None,
    **create_kwargs: Any,
) -> tuple[TestClient, OpsContext, Settings]:
    """返回 ``(client, ops_context, settings)``。"""
    cfg = settings or Settings()
    app = create_app(
        service=service if service is not None else StubService(),
        enable_rate_limit=False,
        settings=cfg,
        **create_kwargs,
    )
    context = mount_ops(app, settings=cfg, db_path=tmp_path / "ops.db")
    return TestClient(app, raise_server_exceptions=False), context, cfg


def seed_user(
    context: OpsContext,
    *,
    username: str,
    password: str,
    role: str = "admin",
    display_name: str = "测试账号",
    must_change_password: bool = False,
    is_active: bool = True,
) -> int:
    """写入一个账号（走真实 PBKDF2 派生），返回 user_id。"""
    hasher = Pbkdf2PasswordHasher()
    password_hash, password_salt = hasher.hash(password, iterations=PBKDF2_ITERATIONS)
    created_at = now_iso()

    def _tx(tx: Any) -> int:
        user_id = context.users.create(
            tx,
            username=username,
            display_name=display_name,
            role=role,
            password_hash=password_hash,
            password_salt=password_salt,
            pwd_iterations=PBKDF2_ITERATIONS,
            must_change_password=must_change_password,
            created_at=created_at,
            created_by="test",
        )
        if not is_active:
            tx.execute("UPDATE ops_users SET is_active = 0 WHERE id = ?", (user_id,))
        return user_id

    return OpsUnitOfWork(context.db).run(_tx)

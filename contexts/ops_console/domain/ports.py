"""ops_console 领域端口（A1 定稿）：application 只依赖它们，不依赖任何适配器。

**事务约定**：所有写方法的第一个参数是 ``tx`` —— 一个由
:class:`UnitOfWorkPort` 打开的、处于 ``BEGIN IMMEDIATE`` 事务中的连接。
这样「业务写 + 审计写」天然在**同一事务**里：审计失败即操作失败，
且账号 / 会话 / 任务 / 审计 / 配置四类写操作不可能绕过 ``with_tx()``。

端口清单：
- :class:`UnitOfWorkPort`：唯一事务入口；
- :class:`PasswordHasherPort`：PBKDF2-HMAC-SHA256 派生与常量时间比对；
- :class:`SessionCodecPort`：会话令牌（jti + {uid, role, exp}）的 HMAC 签名与校验；
- :class:`UserDirectoryPort` / :class:`SessionStorePort` / :class:`TokenStorePort`：
  账号 / 会话 / 令牌持久化；
- :class:`AuditPort`：审计同步落库 + 登录失败计数（锁定判定依据）；
- :class:`HealthPort` / :class:`DocumentAdminPort` / :class:`IngestLockPort` /
  :class:`ConfigPort` / :class:`TaskStorePort`：A2~A6 落地（签名届时补齐）。
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Protocol, Sequence

__all__ = [
    "AuditPort",
    "ConfigPort",
    "DocumentAdminPort",
    "HealthPort",
    "IngestLockPort",
    "PasswordHasherPort",
    "SessionCodecPort",
    "SessionStorePort",
    "TaskStorePort",
    "TokenStorePort",
    "UnitOfWorkPort",
    "UserDirectoryPort",
]


class UnitOfWorkPort(Protocol):
    """唯一事务入口：``run(fn)`` 在一个 ``BEGIN IMMEDIATE`` 事务里执行 ``fn(tx)``。"""

    def run(self, fn: Callable[[Any], Any]) -> Any: ...


class PasswordHasherPort(Protocol):
    """PBKDF2-HMAC-SHA256 派生与校验。"""

    def hash(self, password: str, *, iterations: int) -> tuple[str, str]: ...

    def verify(self, password: str, *, password_hash: str, salt: str, iterations: int) -> bool: ...


class SessionCodecPort(Protocol):
    """会话令牌：``{jti, uid, role, exp}`` 的 HMAC 签名与校验。"""

    def issue(self, *, jti: str, user_id: int, role: str, expires_at: str) -> str: ...

    def verify(self, token: str) -> Mapping[str, Any] | None: ...


class UserDirectoryPort(Protocol):
    """账号目录。"""

    def get_by_username(self, username: str) -> Mapping[str, Any] | None: ...

    def get_by_id(self, user_id: int) -> Mapping[str, Any] | None: ...

    def count_by_role(self, role: str) -> int: ...

    def create(self, tx: Any, *, username: str, display_name: str, role: str,
               password_hash: str, password_salt: str, pwd_iterations: int,
               must_change_password: bool, created_at: str, created_by: str | None) -> int: ...

    def update_password(self, tx: Any, user_id: int, *, password_hash: str,
                        password_salt: str, pwd_iterations: int,
                        must_change_password: bool, updated_at: str) -> None: ...

    def mark_login(self, tx: Any, user_id: int, *, last_login_at: str,
                   failed_attempts: int, locked_until: str | None) -> None: ...


class SessionStorePort(Protocol):
    """会话存储（权威可吊销）。"""

    def create(self, tx: Any, *, jti: str, user_id: int, role: str, created_at: str,
               last_seen_at: str, expires_at: str, ip: str | None, ua: str | None) -> None: ...

    def get(self, jti: str) -> Mapping[str, Any] | None: ...

    def touch(self, tx: Any, jti: str, *, last_seen_at: str, expires_at: str) -> None: ...

    def revoke(self, tx: Any, jti: str, *, revoked_at: str) -> None: ...

    def revoke_all_except(self, tx: Any, user_id: int, *, except_jti: str | None,
                          revoked_at: str) -> int: ...


class TokenStorePort(Protocol):
    """API 令牌（库内只存 sha256）。"""

    def create(self, tx: Any, *, user_id: int, name: str, token_sha256: str, scope: str,
               created_at: str, expires_at: str | None, created_by: str | None) -> int: ...

    def get_by_sha256(self, token_sha256: str) -> Mapping[str, Any] | None: ...

    def get_by_id(self, token_id: int) -> Mapping[str, Any] | None: ...

    def touch(self, tx: Any, token_id: int, *, last_used_at: str) -> None: ...

    def revoke(self, tx: Any, token_id: int, *, revoked_at: str) -> None: ...


class AuditPort(Protocol):
    """审计：同步事务落 SQLite；审计失败即操作失败。

    ``entry`` 不得携带密码、令牌明文、连接串、问题原文（由 application 层校验）。
    """

    def record(self, tx: Any, entry: Mapping[str, Any]) -> None: ...

    def count_denied_logins(self, *, username: str, ip: str, since: str) -> int: ...


class HealthPort(Protocol):
    """依赖健康探测；只探 kg / documents / cache，不调 LLM ping。"""

    def probe(self) -> dict[str, bool]: ...


class DocumentAdminPort(Protocol):
    """资料与知识库管理（入库能力经 application 的入库用例，不在此直接构造适配器）。"""

    def list_documents(self) -> Sequence[dict[str, Any]]: ...

    def register(self, path: str) -> dict[str, Any]: ...


class IngestLockPort(Protocol):
    """入库 / 重建互斥锁：非阻塞，占用即抛 ``IngestBusyError``。"""

    def acquire(self) -> Any: ...

    def release(self) -> None: ...


class ConfigPort(Protocol):
    """配置快照与覆盖层；写只允许白名单 key，且未回填 applied_at 不得落盘。"""

    def snapshot(self) -> dict[str, Any]: ...

    def write_override(self, values: dict[str, Any]) -> None: ...


class TaskStorePort(Protocol):
    """任务与事件存储：状态机 + 幂等键 + 事件表只追加。"""

    def create(self, tx: Any, task: Mapping[str, Any]) -> str: ...

    def append_event(self, tx: Any, task_id: str, event: str,
                     detail: Mapping[str, Any] | None = None) -> int: ...

    def events_after(self, task_id: str, after_seq: int) -> Sequence[dict[str, Any]]: ...

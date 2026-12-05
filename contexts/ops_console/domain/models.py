"""ops_console 领域值对象（A1 定稿）。

只放跨用例共享、且不含任何框架/存储细节的结构。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from contexts.ops_console.domain.enums import Role

__all__ = ["ANONYMOUS", "AuditEntry", "Identity"]


@dataclass(frozen=True)
class Identity:
    """一次请求的已解析身份（``resolve_identity`` 的产物）。

    ``auth_method`` 取值：``cookie`` / ``bearer`` / ``anonymous``。
    令牌明文、密码、连接串一律不进入本对象。
    """

    user_id: int | None = None
    username: str = ""
    display_name: str = ""
    role: Role | None = None
    auth_method: str = "anonymous"
    permissions: tuple[str, ...] = ()
    must_change_password: bool = False
    session_jti: str | None = None
    token_id: int | None = None

    @property
    def is_authenticated(self) -> bool:
        return self.user_id is not None and self.auth_method != "anonymous"


#: 匿名身份（无会话、无令牌）
ANONYMOUS = Identity()


@dataclass(frozen=True)
class AuditEntry:
    """一条审计记录（同步事务落库；失败即操作失败）。

    不得携带密码、令牌明文、连接串、问题原文。
    """

    action: str
    resource: str
    auth_method: str
    result: str = "ok"
    actor_id: int | None = None
    actor_username: str | None = None
    role: str | None = None
    target: str | None = None
    before: dict | None = None
    after: dict | None = None
    reason: str | None = None
    ip: str | None = None
    ua: str | None = None
    request_id: str | None = None
    ts: str = ""
    extra: dict = field(default_factory=dict)

    def to_payload(self) -> dict:
        """转成 ``AuditPort.record`` 的入参（只放契约允许的列）。"""
        return {
            "ts": self.ts,
            "actor_id": self.actor_id,
            "actor_username": self.actor_username,
            "auth_method": self.auth_method,
            "action": self.action,
            "resource": self.resource,
            "target": self.target,
            "before": self.before,
            "after": self.after,
            "reason": self.reason,
            "ip": self.ip,
            "ua": self.ua,
            "request_id": self.request_id,
            "result": self.result,
            "role": self.role,
        }

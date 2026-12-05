"""A6 账号 / API 令牌用例。

约束：
- 只有 admin 能进（路由层 ``users:*`` / ``tokens:*`` 权限）；
- **不能停用/降级最后一个启用中的 admin**（否则后台自锁）；
- 令牌明文只在创建响应出现一次，库内只存 sha256；
- 重置口令的语义 = **吊销全部会话 + 强制改密**，不下发新密码（DTO 无此字段，也避免口令外泄）；
- 所有写操作同步审计。
"""

from __future__ import annotations

import hashlib
import secrets
from typing import Any, Mapping

from contexts.ops_console.domain.clock import now_iso
from contexts.ops_console.domain.enums import Role
from contexts.ops_console.domain.errors import ConflictError, NotFoundError, ValidationError
from contexts.ops_console.domain.models import AuditEntry
from contexts.ops_console.domain.policy import PBKDF2_ITERATIONS, validate_password

__all__ = ["AccountService", "TOKEN_SCOPES"]

#: 令牌作用域
TOKEN_SCOPES = frozenset({"read", "observe", "write"})


class AccountService:
    """账号与令牌管理。"""

    def __init__(self, *, users: Any, tokens: Any, sessions: Any, hasher: Any, audit: Any, uow: Any) -> None:
        self._users = users
        self._tokens = tokens
        self._sessions = sessions
        self._hasher = hasher
        self._audit = audit
        self._uow = uow

    # ------------------------------------------------------------------ 账号

    def list_users(self, *, limit: int = 100) -> dict[str, Any]:
        rows, total = self._users.list_users(limit=limit)
        return {
            "users": [
                {
                    "id": int(row["id"]),
                    "username": str(row["username"]),
                    "display_name": str(row.get("display_name") or ""),
                    "role": str(row.get("role") or "maintainer"),
                    "is_active": bool(row.get("is_active")),
                    "must_change_password": bool(row.get("must_change_password")),
                    "last_login_at": row.get("last_login_at"),
                    "created_at": str(row.get("created_at") or ""),
                }
                for row in rows
            ],
            "total": total,
        }

    def create_user(
        self,
        *,
        username: str,
        display_name: str,
        role: str,
        password: str,
        actor: Mapping[str, Any],
        request_id: str | None,
    ) -> dict[str, Any]:
        name = (username or "").strip().lower()
        if not name or len(name) > 64 or not name.replace("_", "").replace("-", "").isalnum():
            raise ValidationError("用户名只能用字母/数字/下划线/短横线，长度 1~64。")
        if self._users.get_by_username(name) is not None:
            raise ConflictError("用户名已存在。")
        if role not in {item.value for item in Role}:
            raise ValidationError("角色非法。")
        validate_password(password, name)
        password_hash, salt = self._hasher.hash(password, iterations=PBKDF2_ITERATIONS)
        created_at = now_iso()

        def _tx(tx: Any) -> int:
            user_id = self._users.create(
                tx,
                username=name,
                display_name=(display_name or name)[:64],
                role=role,
                password_hash=password_hash,
                password_salt=salt,
                pwd_iterations=PBKDF2_ITERATIONS,
                must_change_password=True,
                created_at=created_at,
                created_by=str(actor.get("username") or ""),
            )
            self._audit.record(
                tx,
                AuditEntry(
                    action="users:create",
                    resource="user",
                    auth_method=str(actor.get("auth_method") or "cookie"),
                    actor_id=actor.get("id"),
                    actor_username=actor.get("username"),
                    role=str(actor.get("role") or ""),
                    target=str(user_id),
                    after={"username": name, "role": role},
                    ip=actor.get("ip"),
                    ua=actor.get("ua"),
                    request_id=request_id,
                ).to_payload(),
            )
            return user_id

        user_id = int(self._uow.run(_tx))
        return {"id": user_id, "username": name, "display_name": (display_name or name)[:64],
                "role": role, "is_active": True, "must_change_password": True,
                "last_login_at": None, "created_at": created_at}

    def update_user(
        self,
        user_id: int,
        *,
        role: str | None,
        is_active: bool | None,
        actor: Mapping[str, Any],
        request_id: str | None,
    ) -> dict[str, Any]:
        row = self._users.get_by_id(int(user_id))
        if row is None:
            raise NotFoundError("账号不存在。")
        target_role = str(role or row["role"])
        target_active = bool(row["is_active"]) if is_active is None else bool(is_active)
        if role is not None and str(role) not in {item.value for item in Role}:
            raise ValidationError("角色非法。")
        was_admin = str(row["role"]) == Role.ADMIN.value and bool(row["is_active"])
        will_admin = target_role == Role.ADMIN.value and target_active
        if was_admin and not will_admin and self._users.count_by_role(Role.ADMIN.value) <= 1:
            raise ConflictError("不能停用或降级最后一个管理员。")
        ts = now_iso()

        def _tx(tx: Any) -> None:
            if role is not None:
                self._users.set_role(tx, int(user_id), role=str(role), updated_at=ts)
            if is_active is not None:
                self._users.set_active(tx, int(user_id), is_active=bool(is_active), updated_at=ts)
            self._audit.record(
                tx,
                AuditEntry(
                    action="users:update",
                    resource="user",
                    auth_method=str(actor.get("auth_method") or "cookie"),
                    actor_id=actor.get("id"),
                    actor_username=actor.get("username"),
                    role=str(actor.get("role") or ""),
                    target=str(user_id),
                    before={"role": str(row["role"]), "is_active": bool(row["is_active"])},
                    after={"role": target_role, "is_active": target_active},
                    ip=actor.get("ip"),
                    ua=actor.get("ua"),
                    request_id=request_id,
                ).to_payload(),
            )

        self._uow.run(_tx)
        updated = self._users.get_by_id(int(user_id)) or row
        return {
            "id": int(updated["id"]),
            "username": str(updated["username"]),
            "display_name": str(updated.get("display_name") or ""),
            "role": str(updated["role"]),
            "is_active": bool(updated["is_active"]),
            "must_change_password": bool(updated.get("must_change_password")),
            "last_login_at": updated.get("last_login_at"),
            "created_at": str(updated.get("created_at") or ""),
        }

    def reset_password(self, user_id: int, *, actor: Mapping[str, Any], request_id: str | None) -> dict[str, Any]:
        row = self._users.get_by_id(int(user_id))
        if row is None:
            raise NotFoundError("账号不存在。")
        ts = now_iso()

        def _tx(tx: Any) -> None:
            tx.execute(
                "UPDATE ops_users SET must_change_password = 1, failed_attempts = 0, "
                "locked_until = NULL, updated_at = ? WHERE id = ?",
                (ts, int(user_id)),
            )
            self._sessions.revoke_all_except(tx, int(user_id), except_jti=None, revoked_at=ts)
            self._audit.record(
                tx,
                AuditEntry(
                    action="users:reset_password",
                    resource="user",
                    auth_method=str(actor.get("auth_method") or "cookie"),
                    actor_id=actor.get("id"),
                    actor_username=actor.get("username"),
                    role=str(actor.get("role") or ""),
                    target=str(user_id),
                    after={"must_change_password": True, "sessions_revoked": True},
                    ip=actor.get("ip"),
                    ua=actor.get("ua"),
                    request_id=request_id,
                ).to_payload(),
            )

        self._uow.run(_tx)
        return {"user_id": int(user_id), "must_change_password": True}

    # ------------------------------------------------------------------ 令牌

    def list_tokens(self, *, limit: int = 100) -> dict[str, Any]:
        rows, total = self._tokens.list_tokens(limit=limit)
        return {
            "tokens": [
                {
                    "id": int(row["id"]),
                    "name": str(row["name"]),
                    "scope": str(row.get("scope") or "read"),
                    "created_at": str(row.get("created_at") or ""),
                    "expires_at": row.get("expires_at"),
                    "revoked_at": row.get("revoked_at"),
                    "last_used_at": row.get("last_used_at"),
                    "created_by": row.get("created_by"),
                }
                for row in rows
            ],
            "total": total,
        }

    def create_token(
        self,
        *,
        name: str,
        scope: str,
        expires_at: str | None,
        actor: Mapping[str, Any],
        request_id: str | None,
    ) -> dict[str, Any]:
        label = (name or "").strip()
        if not label or len(label) > 64:
            raise ValidationError("令牌名称长度 1~64。")
        scope_value = (scope or "read").strip()
        if scope_value not in TOKEN_SCOPES:
            raise ValidationError("scope 只能是 read / observe / write。")
        plain = "xlk_" + secrets.token_urlsafe(32)
        digest = hashlib.sha256(plain.encode("utf-8")).hexdigest()
        ts = now_iso()

        def _tx(tx: Any) -> int:
            token_id = self._tokens.create(
                tx,
                user_id=int(actor.get("id") or 0),
                name=label,
                token_sha256=digest,
                scope=scope_value,
                created_at=ts,
                expires_at=expires_at,
                created_by=str(actor.get("username") or ""),
            )
            self._audit.record(
                tx,
                AuditEntry(
                    action="tokens:create",
                    resource="token",
                    auth_method=str(actor.get("auth_method") or "cookie"),
                    actor_id=actor.get("id"),
                    actor_username=actor.get("username"),
                    role=str(actor.get("role") or ""),
                    target=str(token_id),
                    after={"name": label, "scope": scope_value},
                    ip=actor.get("ip"),
                    ua=actor.get("ua"),
                    request_id=request_id,
                ).to_payload(),
            )
            return token_id

        token_id = int(self._uow.run(_tx))
        return {"id": token_id, "name": label, "token": plain}

    def revoke_token(self, token_id: int, *, actor: Mapping[str, Any], request_id: str | None) -> None:
        row = self._tokens.get_by_id(int(token_id))
        if row is None:
            raise NotFoundError("令牌不存在。")
        ts = now_iso()

        def _tx(tx: Any) -> None:
            self._tokens.revoke(tx, int(token_id), revoked_at=ts)
            self._audit.record(
                tx,
                AuditEntry(
                    action="tokens:revoke",
                    resource="token",
                    auth_method=str(actor.get("auth_method") or "cookie"),
                    actor_id=actor.get("id"),
                    actor_username=actor.get("username"),
                    role=str(actor.get("role") or ""),
                    target=str(token_id),
                    ip=actor.get("ip"),
                    ua=actor.get("ua"),
                    request_id=request_id,
                ).to_payload(),
            )

        self._uow.run(_tx)

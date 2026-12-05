"""A1 鉴权用例：登录 / 登出 / 自助改密 / 会话与令牌解析 / 令牌签发与吊销。

冻结约束：
- 密码：PBKDF2-HMAC-SHA256（600000 轮 + 每用户 salt，iterations 入库）；
  规则 ≥10 位、含字母数字、不含用户名；
- 会话：``jti + {uid, role, exp}`` HMAC 签名，**``ops_sessions`` 权威可吊销**；
  空闲 8h 滑动、绝对 24h；仅在「剩余寿命 < 50% **且** 距上次写库 ≥ 60s」时才续期写库；
- 令牌：``xlk_`` + 32B 随机，库内只存 sha256，可吊销、限 scope，明文仅创建时返回一次；
- 登录失败统一文案；``username + IP`` 5 次 / 15 分钟锁定（判定依据是审计表）；
- 自助改密成功后吊销**除当前会话外**全部会话；审计不记任何密码字段；
- 身份解析唯一入口：先 Cookie 后 Bearer，都不成立即匿名。

分层：只依赖 ``domain``（端口 / 策略 / 时钟 / 令牌规则），不 import 任何适配器。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Mapping

from config.logging_config import get_logger

from contexts.ops_console.application.audit_service import AuditService
from contexts.ops_console.domain.clock import now_utc, parse_iso, shift, to_iso
from contexts.ops_console.domain.enums import Role
from contexts.ops_console.domain.errors import (
    AuthenticationRequired,
    ConflictError,
    NotFoundError,
    PermissionDenied,
    ValidationError,
)
from contexts.ops_console.domain.models import ANONYMOUS, AuditEntry, Identity
from contexts.ops_console.domain.policy import (
    PBKDF2_ITERATIONS,
    PERMISSIONS,
    permissions_of,
    validate_password,
)
from contexts.ops_console.domain.ports import (
    PasswordHasherPort,
    SessionCodecPort,
    SessionStorePort,
    TokenStorePort,
    UnitOfWorkPort,
    UserDirectoryPort,
)
from contexts.ops_console.domain.tokens import TOKEN_PREFIX, generate_token, hash_token

logger = get_logger(__name__)

__all__ = ["AuthService", "LoginResult"]

#: 登录失败统一文案（不区分「账号不存在」与「密码错」）
UNIFIED_LOGIN_MESSAGE = "登录失败：账号或密码错误。"
#: 登录审计动作名（与 ``infrastructure.audit_log.LOGIN_ACTION`` 一致）
LOGIN_ACTION = "auth.login"


@dataclass(frozen=True)
class LoginResult:
    """登录成功的结果：身份 + 待写入 Cookie 的令牌值。"""

    identity: Identity
    cookie_value: str
    session_jti: str
    expires_at: str


class AuthService:
    """鉴权用例。"""

    #: 空闲窗口（滑动过期）
    IDLE_WINDOW_SECONDS = 8 * 3600
    #: 绝对寿命（自签发起）
    ABSOLUTE_TTL_SECONDS = 24 * 3600
    #: 剩余寿命低于该比例才续期
    RENEW_REMAINING_RATIO = 0.5
    #: 两次续期写库的最小间隔
    RENEW_MIN_INTERVAL_SECONDS = 60
    #: 登录失败统计窗口
    LOGIN_WINDOW_SECONDS = 15 * 60
    #: 窗口内允许的失败次数
    LOGIN_MAX_FAILURES = 5

    def __init__(
        self,
        *,
        uow: UnitOfWorkPort,
        users: UserDirectoryPort,
        sessions: SessionStorePort,
        tokens: TokenStorePort,
        hasher: PasswordHasherPort,
        codec: SessionCodecPort,
        audit: AuditService,
    ) -> None:
        self._uow = uow
        self._users = users
        self._sessions = sessions
        self._tokens = tokens
        self._hasher = hasher
        self._codec = codec
        self._audit = audit

    # ------------------------------------------------------------------ 内部

    def _entry(
        self,
        *,
        action: str,
        resource: str,
        result: str,
        auth_method: str,
        actor_id: int | None = None,
        actor_username: str | None = None,
        role: str | None = None,
        target: str | None = None,
        before: dict | None = None,
        after: dict | None = None,
        reason: str | None = None,
        ip: str | None = None,
        ua: str | None = None,
        request_id: str | None = None,
    ) -> dict:
        return AuditEntry(
            action=action,
            resource=resource,
            result=result,
            auth_method=auth_method,
            actor_id=actor_id,
            actor_username=actor_username,
            role=role,
            target=target,
            before=before,
            after=after,
            reason=reason,
            ip=ip,
            ua=ua,
            request_id=request_id,
            ts=to_iso(now_utc()),
        ).to_payload()

    def _identity_from_user(
        self,
        user: Mapping[str, Any],
        *,
        auth_method: str,
        session_jti: str | None = None,
        token_id: int | None = None,
        permissions: tuple[str, ...] | None = None,
    ) -> Identity | None:
        try:
            role = Role(str(user["role"]))
        except (KeyError, ValueError):
            return None
        return Identity(
            user_id=int(user["id"]),
            username=str(user["username"]),
            display_name=str(user.get("display_name") or ""),
            role=role,
            auth_method=auth_method,
            permissions=permissions if permissions is not None else permissions_of(role),
            must_change_password=bool(user.get("must_change_password")),
            session_jti=session_jti,
            token_id=token_id,
        )

    def _deny_login(
        self,
        *,
        username: str,
        ip: str | None,
        ua: str | None,
        request_id: str | None,
        user_id: int | None = None,
        role: str | None = None,
    ) -> None:
        """记录一次登录失败（result=denied），随后由调用方抛统一文案。"""

        def _tx(tx: Any) -> None:
            self._audit.record(
                tx,
                self._entry(
                    action=LOGIN_ACTION,
                    resource="auth",
                    result="denied",
                    auth_method="anonymous",
                    actor_id=user_id,
                    actor_username=username or None,
                    role=role,
                    target=username or None,
                    ip=ip,
                    ua=ua,
                    request_id=request_id,
                ),
            )

        self._uow.run(_tx)

    # ------------------------------------------------------------------ 登录 / 登出 / 改密

    def login(
        self,
        *,
        username: str,
        password: str,
        ip: str | None = None,
        ua: str | None = None,
        request_id: str | None = None,
    ) -> LoginResult:
        """校验凭证并签发会话；任何失败都是**同一条**文案。"""
        name = (username or "").strip()
        now = now_utc()
        since = to_iso(shift(now, seconds=-self.LOGIN_WINDOW_SECONDS))
        failures = self._audit.count_denied_logins(username=name, ip=ip or "", since=since)
        if failures >= self.LOGIN_MAX_FAILURES:
            logger.warning("登录被锁定：窗口内失败次数已达上限")
            raise AuthenticationRequired(UNIFIED_LOGIN_MESSAGE)

        user = self._users.get_by_username(name) if name else None
        if user is None or not bool(user.get("is_active")):
            self._deny_login(username=name, ip=ip, ua=ua, request_id=request_id)
            raise AuthenticationRequired(UNIFIED_LOGIN_MESSAGE)

        if not self._hasher.verify(
            password or "",
            password_hash=str(user["password_hash"]),
            salt=str(user["password_salt"]),
            iterations=int(user["pwd_iterations"]),
        ):
            self._deny_login(
                username=name,
                ip=ip,
                ua=ua,
                request_id=request_id,
                user_id=int(user["id"]),
                role=str(user["role"]),
            )
            raise AuthenticationRequired(UNIFIED_LOGIN_MESSAGE)

        jti = uuid.uuid4().hex
        created_at = to_iso(now)
        expires_at = to_iso(shift(now, seconds=self.IDLE_WINDOW_SECONDS))
        cookie_value = self._codec.issue(
            jti=jti,
            user_id=int(user["id"]),
            role=str(user["role"]),
            expires_at=expires_at,
        )

        def _tx(tx: Any) -> None:
            self._sessions.create(
                tx,
                jti=jti,
                user_id=int(user["id"]),
                role=str(user["role"]),
                created_at=created_at,
                last_seen_at=created_at,
                expires_at=expires_at,
                ip=ip,
                ua=ua,
            )
            self._users.mark_login(
                tx,
                int(user["id"]),
                last_login_at=created_at,
                failed_attempts=0,
                locked_until=None,
            )
            self._audit.record(
                tx,
                self._entry(
                    action=LOGIN_ACTION,
                    resource="auth",
                    result="ok",
                    auth_method="cookie",
                    actor_id=int(user["id"]),
                    actor_username=name,
                    role=str(user["role"]),
                    target=name,
                    ip=ip,
                    ua=ua,
                    request_id=request_id,
                ),
            )

        self._uow.run(_tx)
        identity = self._identity_from_user(user, auth_method="cookie", session_jti=jti)
        if identity is None:  # pragma: no cover - 角色非法时兜底
            raise AuthenticationRequired(UNIFIED_LOGIN_MESSAGE)
        return LoginResult(
            identity=identity,
            cookie_value=cookie_value,
            session_jti=jti,
            expires_at=expires_at,
        )

    def logout(self, *, identity: Identity, ip: str | None = None, ua: str | None = None,
               request_id: str | None = None) -> None:
        """吊销当前会话（幂等）。"""
        if not identity.is_authenticated:
            return
        now = to_iso(now_utc())

        def _tx(tx: Any) -> None:
            if identity.session_jti:
                self._sessions.revoke(tx, identity.session_jti, revoked_at=now)
            self._audit.record(
                tx,
                self._entry(
                    action="auth.logout",
                    resource="auth",
                    result="ok",
                    auth_method=identity.auth_method,
                    actor_id=identity.user_id,
                    actor_username=identity.username,
                    role=identity.role.value if identity.role else None,
                    target=identity.username,
                    ip=ip,
                    ua=ua,
                    request_id=request_id,
                ),
            )

        self._uow.run(_tx)

    def change_password(
        self,
        *,
        identity: Identity,
        current_password: str,
        new_password: str,
        ip: str | None = None,
        ua: str | None = None,
        request_id: str | None = None,
    ) -> None:
        """自助改密；成功后吊销**除当前会话外**的全部会话。"""
        if not identity.is_authenticated or identity.user_id is None:
            raise AuthenticationRequired("登录状态已失效，请重新登录后重试。")
        user = self._users.get_by_id(identity.user_id)
        if user is None or not bool(user.get("is_active")):
            raise AuthenticationRequired("登录状态已失效，请重新登录后重试。")
        if not self._hasher.verify(
            current_password or "",
            password_hash=str(user["password_hash"]),
            salt=str(user["password_salt"]),
            iterations=int(user["pwd_iterations"]),
        ):
            raise AuthenticationRequired("当前密码不正确。")
        validate_password(new_password, str(user["username"]))
        if new_password == current_password:
            raise ValidationError("新密码不得与当前密码相同。")

        password_hash, password_salt = self._hasher.hash(new_password, iterations=PBKDF2_ITERATIONS)
        now = to_iso(now_utc())

        def _tx(tx: Any) -> None:
            self._users.update_password(
                tx,
                int(user["id"]),
                password_hash=password_hash,
                password_salt=password_salt,
                pwd_iterations=PBKDF2_ITERATIONS,
                must_change_password=False,
                updated_at=now,
            )
            revoked = self._sessions.revoke_all_except(
                tx, int(user["id"]), except_jti=identity.session_jti, revoked_at=now
            )
            self._audit.record(
                tx,
                self._entry(
                    action="auth.password",
                    resource="auth",
                    result="ok",
                    auth_method=identity.auth_method,
                    actor_id=int(user["id"]),
                    actor_username=str(user["username"]),
                    role=str(user["role"]),
                    target=str(user["username"]),
                    # 只记轮数与吊销数量，**不记任何密码字段**
                    after={"pwd_iterations": PBKDF2_ITERATIONS, "revoked_sessions": revoked},
                    ip=ip,
                    ua=ua,
                    request_id=request_id,
                ),
            )

        self._uow.run(_tx)

    # ------------------------------------------------------------------ 身份解析

    def authenticate_session(self, token: str) -> Identity | None:
        """校验 Cookie 令牌：签名 → 库内会话 → 账号状态 → 滑动续期。"""
        payload = self._codec.verify(token or "")
        if payload is None:
            return None
        jti = str(payload.get("jti") or "")
        row = self._sessions.get(jti) if jti else None
        if row is None or row.get("revoked_at"):
            return None
        now = now_utc()
        try:
            created = parse_iso(str(row["created_at"]))
            last_seen = parse_iso(str(row["last_seen_at"]))
            expires = parse_iso(str(row["expires_at"]))
        except Exception:
            return None
        if now >= shift(created, seconds=self.ABSOLUTE_TTL_SECONDS):
            return None
        if now >= shift(last_seen, seconds=self.IDLE_WINDOW_SECONDS):
            return None
        if now >= expires:
            return None
        user = self._users.get_by_id(int(row["user_id"]))
        if user is None or not bool(user.get("is_active")):
            return None

        remaining = (expires - now).total_seconds()
        since_last_write = (now - last_seen).total_seconds()
        if (
            remaining < self.IDLE_WINDOW_SECONDS * self.RENEW_REMAINING_RATIO
            and since_last_write >= self.RENEW_MIN_INTERVAL_SECONDS
        ):
            new_expires = min(
                shift(now, seconds=self.IDLE_WINDOW_SECONDS),
                shift(created, seconds=self.ABSOLUTE_TTL_SECONDS),
            )

            def _tx(tx: Any) -> None:
                self._sessions.touch(
                    tx, jti, last_seen_at=to_iso(now), expires_at=to_iso(new_expires)
                )

            self._uow.run(_tx)

        return self._identity_from_user(user, auth_method="cookie", session_jti=jti)

    def authenticate_bearer(self, token: str) -> Identity | None:
        """校验 Bearer 令牌：前缀 → sha256 查库 → 吊销 / 过期 → scope ∩ 角色权限。"""
        if not token or not token.startswith(TOKEN_PREFIX):
            return None
        row = self._tokens.get_by_sha256(hash_token(token))
        if row is None or row.get("revoked_at"):
            return None
        now = now_utc()
        expires_raw = row.get("expires_at")
        if expires_raw:
            try:
                if parse_iso(str(expires_raw)) <= now:
                    return None
            except Exception:
                return None
        user = self._users.get_by_id(int(row["user_id"]))
        if user is None or not bool(user.get("is_active")):
            return None
        scope = {item.strip() for item in str(row.get("scope") or "").split(",") if item.strip()}
        try:
            role = Role(str(user["role"]))
        except ValueError:
            return None
        allowed = set(permissions_of(role))
        permissions = tuple(
            item for item in PERMISSIONS if item in scope and item in allowed
        )

        def _tx(tx: Any) -> None:
            self._tokens.touch(tx, int(row["id"]), last_used_at=to_iso(now))

        self._uow.run(_tx)
        return self._identity_from_user(
            user,
            auth_method="bearer",
            token_id=int(row["id"]),
            permissions=permissions,
        )

    def resolve(self, *, cookie_value: str | None, bearer: str | None) -> Identity:
        """唯一身份解析入口：先 Cookie 后 Bearer，都不成立即匿名。"""
        if cookie_value:
            identity = self.authenticate_session(cookie_value)
            if identity is not None:
                return identity
        if bearer:
            identity = self.authenticate_bearer(bearer)
            if identity is not None:
                return identity
        return ANONYMOUS

    def me(self, identity: Identity) -> dict[str, Any]:
        """``GET /me`` 的响应体（与前端 ``MeResponse`` 逐字段一致）。"""
        if not identity.is_authenticated:
            raise AuthenticationRequired("登录状态已失效，请重新登录后重试。")
        return {
            "username": identity.username,
            "display_name": identity.display_name,
            "role": identity.role.value if identity.role else "employee",
            "permissions": list(identity.permissions),
            "must_change_password": identity.must_change_password,
        }

    # ------------------------------------------------------------------ 令牌签发 / 吊销

    def issue_token(
        self,
        *,
        actor: Identity,
        user_id: int,
        name: str,
        scope: str,
        expires_at: str | None = None,
        ip: str | None = None,
        ua: str | None = None,
        request_id: str | None = None,
    ) -> tuple[int, str]:
        """签发 API 令牌；**仅 admin** 可签发，明文只在这里返回一次。"""
        if actor.role is not Role.ADMIN:
            raise PermissionDenied("仅管理员可签发 API 令牌。")
        owner = self._users.get_by_id(int(user_id))
        if owner is None:
            raise ValidationError("目标账号不存在。")
        scope_items = [item.strip() for item in (scope or "").split(",") if item.strip()]
        if not scope_items:
            raise ValidationError("scope 不能为空。")
        unknown = [item for item in scope_items if item not in PERMISSIONS]
        if unknown:
            raise ValidationError(f"scope 含未知权限：{', '.join(unknown)}")
        plaintext = generate_token()
        created_at = to_iso(now_utc())

        def _tx(tx: Any) -> int:
            token_id = self._tokens.create(
                tx,
                user_id=int(user_id),
                name=name,
                token_sha256=hash_token(plaintext),
                scope=",".join(scope_items),
                created_at=created_at,
                expires_at=expires_at,
                created_by=actor.username or None,
            )
            self._audit.record(
                tx,
                self._entry(
                    action="tokens.create",
                    resource="tokens",
                    result="ok",
                    auth_method=actor.auth_method,
                    actor_id=actor.user_id,
                    actor_username=actor.username,
                    role=actor.role.value if actor.role else None,
                    target=str(owner["username"]),
                    # 只记元信息，**不记明文**
                    after={
                        "token_id": token_id,
                        "name": name,
                        "scope": ",".join(scope_items),
                        "expires_at": expires_at,
                    },
                    ip=ip,
                    ua=ua,
                    request_id=request_id,
                ),
            )
            return token_id

        token_id = self._uow.run(_tx)
        return int(token_id), plaintext

    def revoke_token(
        self,
        *,
        actor: Identity,
        token_id: int,
        ip: str | None = None,
        ua: str | None = None,
        request_id: str | None = None,
    ) -> None:
        """吊销令牌；不存在 → 404，已吊销 → 409。"""
        if actor.role is not Role.ADMIN:
            raise PermissionDenied("仅管理员可吊销 API 令牌。")
        row = self._tokens.get_by_id(int(token_id))
        if row is None:
            raise NotFoundError("令牌不存在。")
        if row.get("revoked_at"):
            raise ConflictError("令牌已吊销。")
        revoked_at = to_iso(now_utc())

        def _tx(tx: Any) -> None:
            self._tokens.revoke(tx, int(token_id), revoked_at=revoked_at)
            self._audit.record(
                tx,
                self._entry(
                    action="tokens.revoke",
                    resource="tokens",
                    result="ok",
                    auth_method=actor.auth_method,
                    actor_id=actor.user_id,
                    actor_username=actor.username,
                    role=actor.role.value if actor.role else None,
                    target=str(token_id),
                    after={"token_id": int(token_id), "revoked_at": revoked_at},
                    ip=ip,
                    ua=ua,
                    request_id=request_id,
                ),
            )

        self._uow.run(_tx)

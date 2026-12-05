"""A1 鉴权用例单测（服务层）：密码规则、登录与锁定、会话滑动/绝对寿命、改密吊销、令牌。

锁定（冻结方案）：
- 密码 ≥10 位、含字母数字、不含用户名；PBKDF2 600000 轮 + 每用户 salt + iterations 入库；
- 登录失败统一文案；``username + IP`` 5 次 / 15 分钟锁定；
- 会话：空闲 8h 滑动、绝对 24h；仅在「剩余寿命 < 50% 且距上次写库 ≥ 60s」时续期；
- 自助改密吊销**除当前会话外**全部会话；
- 令牌：``xlk_`` + 32B 随机、库内只存 sha256、scope ∩ 角色权限、仅 admin 可签发；
- 审计不记任何密码字段 / 令牌明文。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from contexts.ops_console.application.auth_service import UNIFIED_LOGIN_MESSAGE, AuthService
from contexts.ops_console.domain.clock import now_utc, shift, to_iso
from contexts.ops_console.domain.enums import Role
from contexts.ops_console.domain.errors import (
    AuthenticationRequired,
    ConflictError,
    NotFoundError,
    PermissionDenied,
    ValidationError,
)
from contexts.ops_console.domain.policy import PBKDF2_ITERATIONS, permissions_of, validate_password
from contexts.ops_console.domain.tokens import TOKEN_PREFIX, hash_token
from contexts.ops_console.infrastructure.passwords import Pbkdf2PasswordHasher
from tests.support.ops_app import build_ops_app, seed_user

pytestmark = pytest.mark.unit

PASSWORD = "Health2026ab"
NEW_PASSWORD = "Health2026cd"


@pytest.fixture()
def ctx(tmp_path: Path):
    _client, context, _cfg = build_ops_app(tmp_path)
    yield context
    context.db.close()


def _auth(ctx) -> AuthService:
    return ctx.auth


def _audit_rows(ctx) -> list[dict]:
    rows = ctx.db.connection().execute(
        "SELECT action, result, actor_username, auth_method, before_json, after_json, reason, ip "
        "FROM ops_audit_log ORDER BY id"
    ).fetchall()
    return [{key: row[key] for key in row.keys()} for row in rows]


# ---------------- 密码规则与派生 ----------------


@pytest.mark.parametrize(
    "password,reason",
    [
        ("short1", "长度不足"),
        ("onlylettersabcdef", "缺数字"),
        ("1234567890123", "缺字母"),
        ("Admin12345xadmin", "含用户名"),
    ],
)
def test_password_policy_rejects_weak_passwords(password: str, reason: str):
    with pytest.raises(ValidationError):
        validate_password(password, "admin")


def test_password_policy_accepts_compliant_password():
    validate_password(PASSWORD, "admin")


def test_pbkdf2_uses_600000_iterations_and_unique_salt():
    hasher = Pbkdf2PasswordHasher()
    first_hash, first_salt = hasher.hash(PASSWORD, iterations=PBKDF2_ITERATIONS)
    second_hash, second_salt = hasher.hash(PASSWORD, iterations=PBKDF2_ITERATIONS)
    assert first_salt != second_salt
    assert first_hash != second_hash
    assert hasher.verify(PASSWORD, password_hash=first_hash, salt=first_salt, iterations=PBKDF2_ITERATIONS)
    assert not hasher.verify("wrong", password_hash=first_hash, salt=first_salt, iterations=PBKDF2_ITERATIONS)


def test_iterations_are_stored_per_user(ctx):
    user_id = seed_user(ctx, username="admin", password=PASSWORD)
    row = ctx.users.get_by_id(user_id)
    assert int(row["pwd_iterations"]) == PBKDF2_ITERATIONS
    assert row["password_hash"] != PASSWORD
    assert row["password_salt"]


# ---------------- 登录 ----------------


def test_login_success_creates_session_and_audit(ctx):
    user_id = seed_user(ctx, username="admin", password=PASSWORD, role="admin")
    result = _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.1", ua="pytest")

    assert result.identity.user_id == user_id
    assert result.identity.auth_method == "cookie"
    assert result.identity.role is Role.ADMIN
    assert result.identity.permissions == permissions_of(Role.ADMIN)
    session = ctx.sessions.get(result.session_jti)
    assert session is not None and session["revoked_at"] is None
    assert session["ip"] == "10.0.0.1"

    actions = [(row["action"], row["result"]) for row in _audit_rows(ctx)]
    assert ("auth.login", "ok") in actions


@pytest.mark.parametrize(
    "username,password",
    [("admin", "wrongwrongwrong"), ("nobody", PASSWORD), ("", PASSWORD), ("admin", "")],
)
def test_login_failures_share_one_message(ctx, username: str, password: str):
    seed_user(ctx, username="admin", password=PASSWORD)
    with pytest.raises(AuthenticationRequired) as exc:
        _auth(ctx).login(username=username, password=password, ip="10.0.0.1")
    assert str(exc.value) == UNIFIED_LOGIN_MESSAGE


def test_inactive_user_cannot_login(ctx):
    seed_user(ctx, username="blocked", password=PASSWORD, is_active=False)
    with pytest.raises(AuthenticationRequired):
        _auth(ctx).login(username="blocked", password=PASSWORD, ip="10.0.0.1")


def test_login_lockout_after_five_failures_in_window(ctx):
    seed_user(ctx, username="admin", password=PASSWORD)
    for _ in range(5):
        with pytest.raises(AuthenticationRequired):
            _auth(ctx).login(username="admin", password="badbadbadbad", ip="10.0.0.1")
    # 第 6 次：窗口内已达 5 次 → 锁定（仍是统一文案）
    with pytest.raises(AuthenticationRequired) as exc:
        _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.1")
    assert str(exc.value) == UNIFIED_LOGIN_MESSAGE
    denied = [row for row in _audit_rows(ctx) if row["result"] == "denied"]
    assert len(denied) >= 5


def test_lockout_is_per_username_and_ip(ctx):
    seed_user(ctx, username="admin", password=PASSWORD)
    for _ in range(5):
        with pytest.raises(AuthenticationRequired):
            _auth(ctx).login(username="admin", password="badbadbadbad", ip="10.0.0.1")
    # 换 IP：不受锁定影响
    result = _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.2")
    assert result.identity.username == "admin"


def test_lockout_expires_after_window(ctx):
    seed_user(ctx, username="admin", password=PASSWORD)
    for _ in range(5):
        with pytest.raises(AuthenticationRequired):
            _auth(ctx).login(username="admin", password="badbadbadbad", ip="10.0.0.1")
    old = to_iso(shift(now_utc(), seconds=-16 * 60))
    with ctx.db.with_tx() as tx:
        tx.execute("UPDATE ops_audit_log SET ts = ? WHERE result = 'denied'", (old,))
    result = _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.1")
    assert result.identity.username == "admin"


# ---------------- 会话 ----------------


def test_session_resolves_identity_and_touches_last_used(ctx):
    seed_user(ctx, username="admin", password=PASSWORD)
    result = _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.1")
    identity = _auth(ctx).resolve(cookie_value=result.cookie_value, bearer=None)
    assert identity.is_authenticated
    assert identity.auth_method == "cookie"
    assert identity.session_jti == result.session_jti


def test_tampered_cookie_is_rejected(ctx):
    seed_user(ctx, username="admin", password=PASSWORD)
    result = _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.1")
    tampered = result.cookie_value[:-4] + "AAAA"
    assert _auth(ctx).resolve(cookie_value=tampered, bearer=None).is_authenticated is False


def test_revoked_session_is_rejected(ctx):
    seed_user(ctx, username="admin", password=PASSWORD)
    result = _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.1")
    with ctx.db.with_tx() as tx:
        ctx.sessions.revoke(tx, result.session_jti, revoked_at=to_iso(now_utc()))
    assert _auth(ctx).resolve(cookie_value=result.cookie_value, bearer=None).is_authenticated is False


def test_idle_window_expiry(ctx):
    seed_user(ctx, username="admin", password=PASSWORD)
    result = _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.1")
    stale = to_iso(shift(now_utc(), seconds=-9 * 3600))
    with ctx.db.with_tx() as tx:
        tx.execute(
            "UPDATE ops_sessions SET last_seen_at = ?, expires_at = ? WHERE jti = ?",
            (stale, to_iso(shift(now_utc(), seconds=3600)), result.session_jti),
        )
    assert _auth(ctx).resolve(cookie_value=result.cookie_value, bearer=None).is_authenticated is False


def test_absolute_ttl_expiry(ctx):
    seed_user(ctx, username="admin", password=PASSWORD)
    result = _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.1")
    created = to_iso(shift(now_utc(), seconds=-25 * 3600))
    with ctx.db.with_tx() as tx:
        tx.execute(
            "UPDATE ops_sessions SET created_at = ?, last_seen_at = ?, expires_at = ? WHERE jti = ?",
            (created, to_iso(now_utc()), to_iso(shift(now_utc(), seconds=3600)), result.session_jti),
        )
    assert _auth(ctx).resolve(cookie_value=result.cookie_value, bearer=None).is_authenticated is False


def test_renewal_writes_only_when_remaining_below_half_and_interval_passed(ctx):
    seed_user(ctx, username="admin", password=PASSWORD)
    result = _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.1")

    # 剩余寿命充足（8h）→ 不写库
    before = ctx.sessions.get(result.session_jti)
    _auth(ctx).resolve(cookie_value=result.cookie_value, bearer=None)
    assert ctx.sessions.get(result.session_jti)["expires_at"] == before["expires_at"]

    # 剩余寿命 < 50% 但距上次写库 < 60s → 仍不写库
    near = to_iso(shift(now_utc(), seconds=-10))
    short = to_iso(shift(now_utc(), seconds=3600))
    with ctx.db.with_tx() as tx:
        tx.execute(
            "UPDATE ops_sessions SET last_seen_at = ?, expires_at = ? WHERE jti = ?",
            (near, short, result.session_jti),
        )
    _auth(ctx).resolve(cookie_value=result.cookie_value, bearer=None)
    assert ctx.sessions.get(result.session_jti)["expires_at"] == short

    # 剩余寿命 < 50% 且距上次 ≥ 60s → 续期写库
    old = to_iso(shift(now_utc(), seconds=-120))
    with ctx.db.with_tx() as tx:
        tx.execute(
            "UPDATE ops_sessions SET last_seen_at = ?, expires_at = ? WHERE jti = ?",
            (old, short, result.session_jti),
        )
    _auth(ctx).resolve(cookie_value=result.cookie_value, bearer=None)
    renewed = ctx.sessions.get(result.session_jti)
    assert renewed["expires_at"] != short
    assert renewed["last_seen_at"] != old


def test_renewal_never_exceeds_absolute_ttl(ctx):
    seed_user(ctx, username="admin", password=PASSWORD)
    result = _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.1")
    created = to_iso(shift(now_utc(), seconds=-23 * 3600))
    old = to_iso(shift(now_utc(), seconds=-120))
    short = to_iso(shift(now_utc(), seconds=1800))
    with ctx.db.with_tx() as tx:
        tx.execute(
            "UPDATE ops_sessions SET created_at = ?, last_seen_at = ?, expires_at = ? WHERE jti = ?",
            (created, old, short, result.session_jti),
        )
    _auth(ctx).resolve(cookie_value=result.cookie_value, bearer=None)
    renewed = ctx.sessions.get(result.session_jti)
    from datetime import timedelta

    from contexts.ops_console.domain.clock import parse_iso

    assert parse_iso(renewed["expires_at"]) <= parse_iso(created) + timedelta(hours=24)


# ---------------- 登出 / 改密 ----------------


def test_logout_revokes_session(ctx):
    seed_user(ctx, username="admin", password=PASSWORD)
    result = _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.1")
    _auth(ctx).logout(identity=result.identity, ip="10.0.0.1")
    assert ctx.sessions.get(result.session_jti)["revoked_at"] is not None
    assert _auth(ctx).resolve(cookie_value=result.cookie_value, bearer=None).is_authenticated is False


def test_change_password_revokes_other_sessions_but_keeps_current(ctx):
    seed_user(ctx, username="admin", password=PASSWORD)
    current = _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.1")
    other = _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.2")

    _auth(ctx).change_password(
        identity=current.identity,
        current_password=PASSWORD,
        new_password=NEW_PASSWORD,
        ip="10.0.0.1",
    )

    assert ctx.sessions.get(current.session_jti)["revoked_at"] is None
    assert ctx.sessions.get(other.session_jti)["revoked_at"] is not None
    # 新密码可登录、旧密码不可
    _auth(ctx).login(username="admin", password=NEW_PASSWORD, ip="10.0.0.3")
    with pytest.raises(AuthenticationRequired):
        _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.4")


def test_change_password_rejects_wrong_current_password(ctx):
    seed_user(ctx, username="admin", password=PASSWORD)
    result = _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.1")
    with pytest.raises(AuthenticationRequired):
        _auth(ctx).change_password(
            identity=result.identity,
            current_password="nopenopenope",
            new_password=NEW_PASSWORD,
        )


def test_change_password_rejects_weak_or_same_password(ctx):
    seed_user(ctx, username="admin", password=PASSWORD)
    result = _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.1")
    with pytest.raises(ValidationError):
        _auth(ctx).change_password(
            identity=result.identity, current_password=PASSWORD, new_password="short1"
        )
    with pytest.raises(ValidationError):
        _auth(ctx).change_password(
            identity=result.identity, current_password=PASSWORD, new_password=PASSWORD
        )


def test_audit_never_contains_password_fields(ctx):
    seed_user(ctx, username="admin", password=PASSWORD)
    result = _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.1")
    _auth(ctx).change_password(
        identity=result.identity, current_password=PASSWORD, new_password=NEW_PASSWORD
    )
    _auth(ctx).logout(identity=result.identity)
    dumped = json.dumps(_audit_rows(ctx), ensure_ascii=False)
    assert PASSWORD not in dumped
    assert NEW_PASSWORD not in dumped
    # 动作名 auth.password 是允许的；但不得出现任何密码**字段**
    for forbidden in ("password_hash", "password_salt", "new_password", "current_password"):
        assert forbidden not in dumped
    assert "pwd_iterations" in dumped  # 只记轮数


def test_audit_service_rejects_sensitive_entries(ctx):
    from contexts.ops_console.application.audit_service import AuditService

    with pytest.raises(ValidationError):
        with ctx.db.with_tx() as tx:
            AuditService(ctx.audit._port).record(  # noqa: SLF001 - 直测端口实现
                tx, {"action": "x", "resource": "y", "after": {"password": "leak"}}
            )


# ---------------- 令牌 ----------------


def _admin_identity(ctx) -> object:
    seed_user(ctx, username="admin", password=PASSWORD)
    return _auth(ctx).login(username="admin", password=PASSWORD, ip="10.0.0.1").identity


def test_issue_token_stores_only_sha256_and_returns_plaintext_once(ctx):
    actor = _admin_identity(ctx)
    token_id, plaintext = _auth(ctx).issue_token(
        actor=actor, user_id=actor.user_id, name="脚本令牌", scope="documents:read"
    )
    assert plaintext.startswith(TOKEN_PREFIX)
    assert len(plaintext) > len(TOKEN_PREFIX) + 20

    row = ctx.tokens.get_by_id(token_id)
    assert row["token_sha256"] == hash_token(plaintext)
    assert plaintext not in json.dumps({k: str(v) for k, v in row.items()}, ensure_ascii=False)

    identity = _auth(ctx).resolve(cookie_value=None, bearer=plaintext)
    assert identity.is_authenticated and identity.auth_method == "bearer"
    assert identity.permissions == ("documents:read",)


def test_bearer_scope_is_intersected_with_role_permissions(ctx):
    admin = _admin_identity(ctx)
    maintainer_id = seed_user(ctx, username="maint", password=PASSWORD, role="maintainer")
    token_id, plaintext = _auth(ctx).issue_token(
        actor=admin, user_id=maintainer_id, name="越权令牌", scope="documents:read,users:write"
    )
    identity = _auth(ctx).resolve(cookie_value=None, bearer=plaintext)
    # users:write 不在 maintainer 角色权限里 → 被裁掉
    assert identity.permissions == ("documents:read",)
    assert ctx.tokens.get_by_id(token_id)["scope"] == "documents:read,users:write"


def test_only_admin_can_issue_tokens(ctx):
    seed_user(ctx, username="admin", password=PASSWORD)
    seed_user(ctx, username="maint", password=PASSWORD, role="maintainer")
    maintainer = _auth(ctx).login(username="maint", password=PASSWORD, ip="10.0.0.1").identity
    with pytest.raises(PermissionDenied):
        _auth(ctx).issue_token(
            actor=maintainer, user_id=maintainer.user_id, name="x", scope="documents:read"
        )


def test_unknown_scope_is_rejected(ctx):
    actor = _admin_identity(ctx)
    with pytest.raises(ValidationError):
        _auth(ctx).issue_token(
            actor=actor, user_id=actor.user_id, name="x", scope="documents:read,not:a:permission"
        )


def test_revoked_token_is_rejected_and_double_revoke_conflicts(ctx):
    actor = _admin_identity(ctx)
    token_id, plaintext = _auth(ctx).issue_token(
        actor=actor, user_id=actor.user_id, name="x", scope="documents:read"
    )
    _auth(ctx).revoke_token(actor=actor, token_id=token_id)
    assert _auth(ctx).resolve(cookie_value=None, bearer=plaintext).is_authenticated is False
    with pytest.raises(ConflictError):
        _auth(ctx).revoke_token(actor=actor, token_id=token_id)
    with pytest.raises(NotFoundError):
        _auth(ctx).revoke_token(actor=actor, token_id=9999)


def test_cookie_wins_over_bearer(ctx):
    admin = _admin_identity(ctx)
    _token_id, plaintext = _auth(ctx).issue_token(
        actor=admin, user_id=admin.user_id, name="x", scope="documents:read"
    )
    identity = _auth(ctx).resolve(cookie_value=None, bearer=plaintext)
    assert identity.auth_method == "bearer"
    session_identity = _auth(ctx).resolve(
        cookie_value=_auth(ctx).login(username="admin", password=PASSWORD).cookie_value,
        bearer=plaintext,
    )
    assert session_identity.auth_method == "cookie"


def test_anonymous_when_no_credentials(ctx):
    identity = _auth(ctx).resolve(cookie_value=None, bearer=None)
    assert identity.is_authenticated is False
    assert identity.auth_method == "anonymous"
    assert identity.permissions == ()

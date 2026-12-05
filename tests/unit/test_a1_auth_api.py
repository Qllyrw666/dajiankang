"""A1 鉴权接口单测（接口层）：状态码、Cookie 属性、CSRF、越权、中间件顺序、admin 路由元测试。

锁定（冻结方案 + Gate）：
- 401 / 403 语义正确（``UNAUTHORIZED`` / ``FORBIDDEN``），错误体三字段；
- Cookie ``xinglin_sid``：HttpOnly / SameSite=Lax / Path=/api/v1 / Secure=cookie_secure；
- Cookie 认证的非 GET 缺同源 Origin → 403；同源 Origin 或 ``Sec-Fetch-Site: same-origin`` 放行；
  Bearer **免 Origin**；
- 越权（缺权限）→ 403；
- 员工端阶段②：有会话带身份（/ask 也受 CSRF 约束）、无会话照旧；
  阶段③开关 ``require_auth_for_ask`` 收紧为 401；
- ``app.routes`` 中每条 ``/api/v1/admin/*`` 都在声明式路由表内且 permission 非空
  （含负向自检：偷偷加一条未登记的 admin 路由必须被查出）；
- 中间件顺序：RequestId 最外，Identity 在其内侧。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import APIRouter, Depends, FastAPI

from config.settings import Settings
from contexts.medical_qa.interfaces.schemas import ErrorCode
from contexts.ops_console.interfaces import routes as routes_module
from contexts.ops_console.interfaces.dependencies import require
from contexts.ops_console.interfaces.routes import (
    ADMIN_ROUTES,
    AUTH_ROUTES,
    iter_route_keys,
    verify_admin_routes,
)
from tests.support.ops_app import ORIGIN, build_ops_app, seed_user

pytestmark = pytest.mark.unit

PASSWORD = "Health2026ab"
PREFIX = "/api/v1"
QUESTION = {"question": "难产有哪些症状"}


@pytest.fixture()
def app_bundle(tmp_path: Path):
    client, context, cfg = build_ops_app(tmp_path)
    seed_user(context, username="admin", password=PASSWORD, role="admin")
    seed_user(context, username="maint", password=PASSWORD, role="maintainer")
    yield client, context, cfg
    context.db.close()


def _login(client, username: str = "admin", password: str = PASSWORD):
    return client.post(f"{PREFIX}/auth/login", json={"username": username, "password": password})


# ---------------- 登录 / Cookie / 401 ----------------


def test_login_sets_cookie_with_all_attributes(app_bundle):
    client, _ctx, _cfg = app_bundle
    response = _login(client)
    assert response.status_code == 200
    raw = response.headers.get("set-cookie") or ""
    assert raw.startswith("xinglin_sid=")
    assert "HttpOnly" in raw
    assert "SameSite=lax" in raw
    assert "Path=/api/v1" in raw
    assert "Secure" not in raw  # cookie_secure 默认 false


def test_login_sets_secure_when_configured(tmp_path: Path):
    cfg = Settings(cookie_secure=True)
    client, context, _ = build_ops_app(tmp_path, settings=cfg)
    seed_user(context, username="admin", password=PASSWORD)
    raw = _login(client).headers.get("set-cookie") or ""
    assert "Secure" in raw
    context.db.close()


def test_login_response_is_me_shape(app_bundle):
    client, _ctx, _cfg = app_bundle
    body = _login(client).json()
    assert set(body) == {"username", "display_name", "role", "permissions", "must_change_password"}
    assert body["role"] == "admin"
    assert "config:write" in body["permissions"]
    assert body["must_change_password"] is False


def test_login_failure_is_401_with_unified_message(app_bundle):
    client, _ctx, _cfg = app_bundle
    response = _login(client, password="wrongwrongwrong")
    assert response.status_code == 401
    body = response.json()
    assert body["code"] == ErrorCode.UNAUTHORIZED.value
    assert body["message"] == "登录失败：账号或密码错误。"
    assert body["request_id"]
    assert "set-cookie" not in {key.lower() for key in response.headers}


def test_me_requires_authentication(app_bundle):
    client, _ctx, _cfg = app_bundle
    response = client.get(f"{PREFIX}/me")
    assert response.status_code == 401
    assert response.json()["code"] == ErrorCode.UNAUTHORIZED.value


def test_me_returns_permissions_after_login(app_bundle):
    client, _ctx, _cfg = app_bundle
    _login(client)
    body = client.get(f"{PREFIX}/me").json()
    assert body["username"] == "admin"
    assert body["permissions"]


def test_logout_clears_cookie_and_revokes(app_bundle):
    client, _ctx, _cfg = app_bundle
    _login(client)
    response = client.post(f"{PREFIX}/auth/logout", headers={"Origin": ORIGIN})
    assert response.status_code == 204
    assert "xinglin_sid=" in (response.headers.get("set-cookie") or "")
    assert client.get(f"{PREFIX}/me").status_code == 401


def test_request_id_present_on_auth_errors(app_bundle):
    client, _ctx, _cfg = app_bundle
    response = client.get(f"{PREFIX}/me")
    assert response.headers.get("X-Request-ID")
    assert response.json()["request_id"] == response.headers.get("X-Request-ID")


# ---------------- CSRF ----------------


def test_cookie_post_without_origin_is_403(app_bundle):
    client, _ctx, _cfg = app_bundle
    _login(client)
    response = client.post(f"{PREFIX}/auth/logout")
    assert response.status_code == 403
    assert response.json()["code"] == ErrorCode.FORBIDDEN.value


def test_cookie_post_with_same_origin_passes(app_bundle):
    client, _ctx, _cfg = app_bundle
    _login(client)
    assert client.post(f"{PREFIX}/auth/logout", headers={"Origin": ORIGIN}).status_code == 204


def test_cookie_post_with_sec_fetch_site_same_origin_passes(app_bundle):
    client, _ctx, _cfg = app_bundle
    _login(client)
    response = client.post(f"{PREFIX}/auth/logout", headers={"Sec-Fetch-Site": "same-origin"})
    assert response.status_code == 204


def test_cookie_post_with_cross_site_origin_is_403(app_bundle):
    client, _ctx, _cfg = app_bundle
    _login(client)
    response = client.post(f"{PREFIX}/auth/logout", headers={"Origin": "https://evil.example.com"})
    assert response.status_code == 403


def test_cookie_get_needs_no_origin(app_bundle):
    client, _ctx, _cfg = app_bundle
    _login(client)
    assert client.get(f"{PREFIX}/me").status_code == 200


def test_bearer_needs_no_origin(app_bundle):
    client, context, _cfg = app_bundle
    admin_id = context.users.get_by_username("admin")["id"]
    actor = context.auth.login(username="admin", password=PASSWORD).identity
    _token_id, plaintext = context.auth.issue_token(
        actor=actor, user_id=admin_id, name="脚本令牌", scope="overview:read"
    )
    from fastapi.testclient import TestClient

    fresh = TestClient(client.app, raise_server_exceptions=False)  # 新客户端：无 Cookie
    logout = fresh.post(f"{PREFIX}/auth/logout", headers={"Authorization": f"Bearer {plaintext}"})
    assert logout.status_code == 204  # Bearer 免 Origin
    me = fresh.get(f"{PREFIX}/me", headers={"Authorization": f"Bearer {plaintext}"})
    assert me.status_code == 200
    assert me.json()["permissions"] == ["overview:read"]


def test_anonymous_post_needs_no_origin(app_bundle):
    client, _ctx, _cfg = app_bundle
    response = client.post(f"{PREFIX}/auth/login", json={"username": "x", "password": "y"})
    assert response.status_code == 401  # 无 Cookie → CSRF 不适用


# ---------------- 越权 ----------------


def _probe_router() -> APIRouter:
    router = APIRouter()

    @router.get("/admin/_probe", dependencies=[Depends(require("config", "write"))])
    async def _probe() -> dict:
        return {"ok": True}

    return router


def test_missing_permission_is_403(tmp_path: Path):
    client, context, _cfg = build_ops_app(tmp_path)
    seed_user(context, username="maint", password=PASSWORD, role="maintainer")
    client.app.include_router(_probe_router(), prefix=PREFIX)

    _login(client, username="maint")
    response = client.get(f"{PREFIX}/admin/_probe")
    assert response.status_code == 403
    assert response.json()["code"] == ErrorCode.FORBIDDEN.value
    context.db.close()


def test_admin_can_call_permission_protected_route(tmp_path: Path):
    client, context, _cfg = build_ops_app(tmp_path)
    seed_user(context, username="admin", password=PASSWORD, role="admin")
    client.app.include_router(_probe_router(), prefix=PREFIX)

    _login(client)
    assert client.get(f"{PREFIX}/admin/_probe").status_code == 200
    context.db.close()


def test_unauthenticated_permission_route_is_401(tmp_path: Path):
    client, context, _cfg = build_ops_app(tmp_path)
    client.app.include_router(_probe_router(), prefix=PREFIX)
    response = client.get(f"{PREFIX}/admin/_probe")
    assert response.status_code == 401
    context.db.close()


# ---------------- 员工端阶段② / 阶段③ ----------------


def test_anonymous_ask_still_works(app_bundle):
    client, _ctx, _cfg = app_bundle
    assert client.post(f"{PREFIX}/ask", json=QUESTION).status_code == 200


def test_ask_with_session_carries_identity_and_csrf_applies(app_bundle):
    """阶段②：有会话带身份 —— /ask 也受 Cookie CSRF 约束（证明身份已解析并生效）。"""
    client, _ctx, _cfg = app_bundle
    _login(client)
    assert client.post(f"{PREFIX}/ask", json=QUESTION).status_code == 403
    assert client.post(f"{PREFIX}/ask", json=QUESTION, headers={"Origin": ORIGIN}).status_code == 200


def test_require_auth_for_ask_tightens_to_401(tmp_path: Path):
    cfg = Settings(require_auth_for_ask=True)
    client, context, _ = build_ops_app(tmp_path, settings=cfg)
    seed_user(context, username="admin", password=PASSWORD)

    anonymous = client.post(f"{PREFIX}/ask", json=QUESTION)
    assert anonymous.status_code == 401
    assert anonymous.json()["code"] == ErrorCode.UNAUTHORIZED.value

    _login(client)
    with_session = client.post(f"{PREFIX}/ask", json=QUESTION, headers={"Origin": ORIGIN})
    assert with_session.status_code == 200
    context.db.close()


def test_health_and_meta_do_not_depend_on_ops_db(app_bundle):
    client, context, _cfg = app_bundle
    context.db.close()  # 运维库不可用
    assert client.get(f"{PREFIX}/health").status_code == 200
    assert client.get(f"{PREFIX}/meta").status_code == 200
    assert client.get("/health").status_code == 200


# ---------------- admin 路由元测试 ----------------


def test_every_admin_route_is_declared_with_permission(app_bundle):
    client, _ctx, _cfg = app_bundle
    assert verify_admin_routes(client.app) == []


def test_auth_routes_are_mounted(app_bundle):
    client, _ctx, _cfg = app_bundle
    keys = iter_route_keys(client.app)
    for spec in AUTH_ROUTES:
        assert (spec.method.upper(), f"{PREFIX}{spec.path}") in keys


def test_undeclared_admin_route_is_detected(app_bundle):
    """负向自检：偷偷挂一条未登记的 /admin 路由必须被元测试查出。"""
    client, _ctx, _cfg = app_bundle
    router = APIRouter()

    @router.get("/admin/sneaky")
    async def _sneaky() -> dict:
        return {"ok": True}

    client.app.include_router(router, prefix=PREFIX)
    problems = verify_admin_routes(client.app)
    assert any("未登记的 admin 路由" in problem for problem in problems), problems


def test_declared_but_unmounted_admin_route_is_detected(monkeypatch):
    extra = routes_module.RouteSpec("GET", "/admin/ghost", "overview:read", lambda: None)
    monkeypatch.setattr(routes_module, "ADMIN_ROUTES", [*ADMIN_ROUTES, extra])
    problems = routes_module.verify_admin_routes(FastAPI())
    assert any("已登记但未挂载" in problem for problem in problems)


def test_declared_and_mounted_admin_route_passes(monkeypatch):
    """正向自检：登记 + 真的挂上 → 元测试不得误报。"""

    async def _ok() -> dict:
        return {"ok": True}

    spec = routes_module.RouteSpec("GET", "/admin/ok", "overview:read", _ok)
    monkeypatch.setattr(routes_module, "ADMIN_ROUTES", [spec])
    app = FastAPI()
    app.include_router(routes_module.build_admin_router(), prefix=PREFIX)
    assert routes_module.verify_admin_routes(app) == []


def test_admin_route_without_permission_is_detected(monkeypatch):
    bad = routes_module.RouteSpec("GET", "/admin/noperm", "", lambda: None)
    monkeypatch.setattr(routes_module, "ADMIN_ROUTES", [bad])
    problems = routes_module.verify_admin_routes(FastAPI())
    assert any("缺少权限声明" in problem for problem in problems)


def test_admin_route_with_unknown_permission_is_detected(monkeypatch):
    bad = routes_module.RouteSpec("GET", "/admin/badperm", "not:a:permission", lambda: None)
    monkeypatch.setattr(routes_module, "ADMIN_ROUTES", [bad])
    problems = routes_module.verify_admin_routes(FastAPI())
    assert any("权限不在目录内" in problem for problem in problems)


# ---------------- 中间件顺序 ----------------


def test_identity_middleware_sits_inside_request_id(app_bundle):
    client, _ctx, _cfg = app_bundle
    names = [item.cls.__name__ for item in client.app.user_middleware]
    assert names[0] == "RequestIdMiddleware"
    assert "IdentityMiddleware" in names
    assert names.index("IdentityMiddleware") > names.index("RequestIdMiddleware")

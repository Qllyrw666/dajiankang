"""S6 批次 6.2 单测：分层方向守护、应用工厂与依赖注入。

锁定用户裁决 S6 边界 4：「保留存活探针；main.py 改为调用 interfaces 层的
create_app 工厂，新增守护测试锁住 interfaces→application→domain 依赖方向」。

守护内容：
- application / domain / fallback 不得 import interfaces、fastapi / starlette；
- domain 不得 import 任何外部框架（沿用 S5 守护口径）；
- interfaces 不得 import scripts、不得直接 import infrastructure 的适配器实现
  （只允许引用 infrastructure.errors 的异常类型与 composition 组合根）；
- main.py 复用 interfaces 工厂，且 S0 存活探针契约不变；
- create_app 不构造真实服务（qa_service 为 None，懒装配）；
- 依赖注入可注入替身、限流参数可配置、受保护路径精确。

纯单元测试：不连 Neo4j / Milvus / Redis / LLM，不加载模型。
"""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from config.settings import PROJECT_ROOT
from contexts.medical_qa.interfaces.app import create_app
from contexts.medical_qa.interfaces.dependencies import get_ask_timeout, get_qa_service
from contexts.medical_qa.interfaces.rate_limit import FixedWindowLimiter

pytestmark = pytest.mark.unit

_ROOT = PROJECT_ROOT / "contexts" / "medical_qa"

_INNER_LAYERS = ("domain", "application", "fallback")
_FORBIDDEN_IN_INNER = re.compile(
    r"^\s*(?:from|import)\s+"
    r"(?:contexts\.medical_qa\.interfaces|fastapi|starlette|scripts\b)",
    re.M,
)
_EXTERNAL_IMPORT = re.compile(
    r"^\s*(?:from|import)\s+"
    r"(?:redis|fakeredis|langgraph|langchain|neo4j|pymilvus|fastapi|starlette|scripts)\b",
    re.M,
)
# interfaces 只允许异常契约类型，不得直接依赖具体适配器
_ADAPTER_IMPORT = re.compile(
    r"^\s*from\s+contexts\.medical_qa\.infrastructure\."
    r"(?!errors\b)(\w+)\s+import\b",
    re.M,
)


def _sources(dirs: tuple[str, ...]) -> list[tuple[Path, str]]:
    out: list[tuple[Path, str]] = []
    for d in dirs:
        for path in sorted((_ROOT / d).glob("*.py")):
            out.append((path, path.read_text(encoding="utf-8")))
    return out


def test_inner_layers_never_import_interfaces_or_http_framework():
    for path, source in _sources(_INNER_LAYERS):
        match = _FORBIDDEN_IN_INNER.search(source)
        assert match is None, (
            f"{path.relative_to(PROJECT_ROOT)} 出现反向/越层依赖: {match.group(0).strip()}"
        )


def test_domain_has_no_external_framework_dependencies():
    for path, source in _sources(("domain",)):
        match = _EXTERNAL_IMPORT.search(source)
        assert match is None, f"{path.name} 出现外部依赖: {match.group(0).strip()}"


def test_interfaces_do_not_import_concrete_infrastructure_adapters():
    for path, source in _sources(("interfaces",)):
        match = _ADAPTER_IMPORT.search(source)
        assert match is None, (
            f"{path.relative_to(PROJECT_ROOT)} 不应直接依赖适配器实现: {match.group(0).strip()}"
        )


def test_interfaces_do_not_import_scripts():
    pattern = re.compile(r"^\s*(?:from\s+scripts\b|import\s+scripts\b)", re.M)
    for path, source in _sources(("interfaces",)):
        assert not pattern.search(source), f"{path.name} 出现对 scripts 的反向依赖"


def test_main_reuses_interfaces_factory():
    source = (PROJECT_ROOT / "main.py").read_text(encoding="utf-8")
    assert "from contexts.medical_qa.interfaces.app import create_app" in source
    assert "app: FastAPI = create_app()" in source
    # 入口不再自己定义路由逻辑
    assert "@app." not in source


def test_s0_liveness_probe_contract_is_preserved():
    client = TestClient(create_app())
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert "大健康" in body["service"]
    assert "sk-" not in response.text


def test_create_app_does_not_build_real_service():
    app = create_app()
    assert app.state.qa_service is None
    assert getattr(app.state, "qa_overrides", None) == {}


def test_injected_service_and_timeout_are_used():
    stub = MagicMock()
    stub.health.return_value = {"knowledge_graph": True, "cache": False}
    app = create_app(service=stub, ask_timeout_seconds=1.5, enable_rate_limit=False)
    assert app.state.qa_service is stub

    request = MagicMock()
    request.app = app
    assert get_qa_service(request) is stub
    assert get_ask_timeout(request) == 1.5

    client = TestClient(app)
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "degraded"
    assert body["dependencies"] == {"knowledge_graph": True, "cache": False}
    assert body["request_id"] == r.headers["X-Request-ID"]
    stub.health.assert_called_once()


def test_rate_limit_is_configurable_and_path_scoped():
    limiter = FixedWindowLimiter(max_requests=2, window_seconds=60.0)
    assert limiter.allow("1.2.3.4", now=0.0)[0] is True
    assert limiter.allow("1.2.3.4", now=1.0)[0] is True
    allowed, retry = limiter.allow("1.2.3.4", now=2.0)
    assert allowed is False and retry > 0
    # 不同客户端互不影响
    assert limiter.allow("5.6.7.8", now=2.0)[0] is True
    # 窗口滑动后恢复
    assert limiter.allow("1.2.3.4", now=61.0)[0] is True
    limiter.reset()
    assert limiter.bucket_count == 0


def test_limiter_is_thread_safe_under_concurrent_calls():
    from concurrent.futures import ThreadPoolExecutor

    limiter = FixedWindowLimiter(max_requests=50, window_seconds=60.0)

    def _hit(_: int) -> bool:
        return limiter.allow("same-key", now=0.0)[0]

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_hit, range(100)))
    assert sum(results) == 50

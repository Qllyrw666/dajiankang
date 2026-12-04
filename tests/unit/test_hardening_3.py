"""批 3 硬化回归：生命周期与并发。

覆盖：
- 懒建连在并发首调下**只建一份**（Neo4j 驱动 / Redis 客户端 / 图谱名称表）；
- ``close()`` 幂等、关闭后不再重建连接（缓存按不可用处理，问答不受影响）；
- ``QADependencies`` 资源登记去重、逆序释放、单个失败不阻断其余资源；
- 组合根把共享只读客户端登记为服务资源，``QAService.close()`` 能真正释放驱动；
- FastAPI lifespan 退出时调用服务 ``close()``；
- 并发问答不共享可变 ``Answer`` 实例（L1 缓存解码隔离）。

全部为纯单元测试：不连 Neo4j / Milvus / Redis / LLM。
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from contexts.medical_qa.application.graph import QAService
from contexts.medical_qa.application.state import QADependencies
from contexts.medical_qa.composition import build_dependencies
from contexts.medical_qa.domain.enums import AnswerStatus, ReliabilityLevel
from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.infrastructure import neo4j_client as neo4j_client_module
from contexts.medical_qa.infrastructure import redis_cache as redis_cache_module
from contexts.medical_qa.infrastructure.entity_resolver import ALL_NAMES_CYPHERS, GraphEntityResolver
from contexts.medical_qa.infrastructure.errors import ServiceUnavailableError
from contexts.medical_qa.infrastructure.local_cache import LayeredCacheAdapter
from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient
from contexts.medical_qa.infrastructure.redis_cache import RedisCacheAdapter
from contexts.medical_qa.interfaces.app import create_app

pytestmark = pytest.mark.unit

_THREADS = 12


def _run_concurrently(fn: Any, threads: int = _THREADS) -> None:
    """用 barrier 让所有线程尽量同时进入被测的懒加载临界区。"""
    barrier = threading.Barrier(threads)
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            barrier.wait(timeout=5)
            fn()
        except BaseException as exc:  # noqa: BLE001 - 线程内异常需要回传主线程
            errors.append(exc)

    pool = [threading.Thread(target=worker) for _ in range(threads)]
    for t in pool:
        t.start()
    for t in pool:
        t.join(timeout=10)
    assert not errors, errors


# ---------------- Neo4j 驱动：并发只建一份 + 关闭幂等 ----------------

def test_neo4j_driver_is_created_once_under_concurrency(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[Any] = []

    def fake_driver(*args: Any, **kwargs: Any) -> Any:
        time.sleep(0.01)  # 放大「检查 → 创建」窗口，无锁实现会建出多份
        driver = MagicMock()
        created.append(driver)
        return driver

    monkeypatch.setattr(
        neo4j_client_module, "GraphDatabase", SimpleNamespace(driver=fake_driver)
    )
    client = Neo4jReadOnlyClient()

    _run_concurrently(client._get_driver)

    assert len(created) == 1, "并发首调只能建一份驱动，否则连接池与脉动线程会泄漏"
    assert client.is_open is True


def test_neo4j_client_close_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    driver = MagicMock()
    monkeypatch.setattr(
        neo4j_client_module, "GraphDatabase", SimpleNamespace(driver=lambda *a, **k: driver)
    )
    client = Neo4jReadOnlyClient()
    client._get_driver()

    client.close()
    client.close()

    assert driver.close.call_count == 1
    assert client.is_open is False


# ---------------- Redis 客户端：并发只建一份 + 关闭后不重建 ----------------

def test_redis_client_is_created_once_under_concurrency(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[Any] = []

    def fake_redis(**kwargs: Any) -> Any:
        time.sleep(0.01)
        client = MagicMock()
        created.append(client)
        return client

    monkeypatch.setattr(redis_cache_module.redis, "Redis", fake_redis)
    adapter = RedisCacheAdapter(breaker_cooldown_seconds=0)

    _run_concurrently(adapter._get_client)

    assert len(created) == 1, "并发首调只能建一个 redis 客户端（一套连接池）"


def test_redis_adapter_close_is_idempotent_and_never_rebuilds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []

    def fake_redis(**kwargs: Any) -> Any:
        client = MagicMock()
        calls.append(1)
        return client

    monkeypatch.setattr(redis_cache_module.redis, "Redis", fake_redis)
    adapter = RedisCacheAdapter(breaker_cooldown_seconds=0)
    client = adapter._get_client()

    adapter.close()
    adapter.close()

    assert client.close.call_count == 1
    assert adapter.is_closed is True
    # 关闭后缓存按不可用处理：不抛、不重建连接池
    assert adapter.get("k") is None
    assert adapter.ping() is False
    assert adapter._get_client() is None
    assert len(calls) == 1


# ---------------- 分层缓存：close 清 L1 并释放 L2 ----------------

def test_layered_cache_close_clears_l1_and_closes_secondary() -> None:
    secondary = MagicMock()
    secondary.get.return_value = None
    cache = LayeredCacheAdapter(secondary)

    cache.set("k", Answer(text="回答", status=AnswerStatus.OK))
    assert len(cache.local) == 1

    cache.close()

    assert len(cache.local) == 0
    assert secondary.close.call_count == 1
    cache.close()  # 幂等：重复关闭不抛


def test_layered_cache_close_tolerates_secondary_without_close() -> None:
    class NoClose:
        def get(self, key: str) -> Answer | None:
            return None

        def set(self, key: str, value: Answer) -> None:
            return None

        def ping(self) -> bool:
            return False

    cache = LayeredCacheAdapter(NoClose())
    cache.close()  # 不抛


# ---------------- QADependencies：登记去重 / 逆序 / 异常静默 ----------------

class _Resource:
    def __init__(self, name: str, log: list[str], *, boom: bool = False) -> None:
        self._name = name
        self._log = log
        self._boom = boom

    def close(self) -> None:
        self._log.append(self._name)
        if self._boom:
            raise RuntimeError("close failed")


def _deps_with(resources: list[Any]) -> QADependencies:
    fake = MagicMock()
    return QADependencies(
        kg=fake,
        documents=fake,
        llm=fake,
        cache=fake,
        reliability=fake,
        intent_fallback=fake,
        entity_hints=fake,
        resources=resources,
    )


def test_dependencies_close_releases_in_reverse_order_once() -> None:
    log: list[str] = []
    first, second, boom = (
        _Resource("first", log),
        _Resource("second", log),
        _Resource("boom", log, boom=True),
    )

    deps = _deps_with([first, second, second, boom])
    deps.close()
    deps.close()

    assert log == ["boom", "second", "first"], "应逆序释放、去重、且单个失败不阻断其余资源"
    assert deps.closed is True


def test_dependencies_close_skips_objects_without_close() -> None:
    deps = _deps_with([object()])
    deps.close()  # 不抛


# ---------------- QAService：close 幂等 / 上下文管理 ----------------

def test_service_close_is_idempotent_and_releases_registered_resources() -> None:
    log: list[str] = []
    resource = _Resource("shared", log)
    service = QAService(_deps_with([resource]))

    service.close()
    service.close()

    assert log == ["shared"]


def test_service_supports_context_manager() -> None:
    log: list[str] = []
    with QAService(_deps_with([_Resource("ctx", log)])):
        pass
    assert log == ["ctx"]


# ---------------- 组合根：共享客户端归服务所有并随 close 释放 ----------------

def test_composition_registers_shared_neo4j_client_for_closure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver = MagicMock()
    monkeypatch.setattr(
        neo4j_client_module, "GraphDatabase", SimpleNamespace(driver=lambda *a, **k: driver)
    )

    deps = build_dependencies(
        overrides={
            "documents": MagicMock(),
            "llm": MagicMock(),
            "cache": MagicMock(),
            "reliability": MagicMock(),
            "intent_fallback": MagicMock(),
        }
    )
    shared = deps.kg.client
    assert shared is deps.entity_hints.client

    assert shared._get_driver() is driver  # 触发懒建连（不发起真实网络请求）
    deps.close()

    assert driver.close.call_count == 1, "组合根必须登记共享客户端，否则驱动永不释放"
    assert shared.is_open is False


def test_composition_does_not_close_injected_overrides() -> None:
    fake = MagicMock()
    deps = build_dependencies(
        overrides={
            "kg": fake,
            "documents": fake,
            "llm": fake,
            "cache": fake,
            "reliability": fake,
            "intent_fallback": fake,
            "entity_hints": fake,
        }
    )
    deps.close()
    assert fake.close.call_count == 0, "替身所有权归调用方，组合根不得代为关闭"


# ---------------- 图谱名称表：并发只读一次 / 失败不永久固化 ----------------

def test_entity_names_are_loaded_once_under_concurrency() -> None:
    client = MagicMock()

    def slow_query(*args: Any, **kwargs: Any) -> list[dict]:
        time.sleep(0.01)
        return []

    client.query.side_effect = slow_query
    resolver = GraphEntityResolver(client=client)

    _run_concurrently(lambda: resolver.resolve("难产"))

    assert client.query.call_count == len(ALL_NAMES_CYPHERS)


def test_entity_names_failure_is_cooldowned_then_retried() -> None:
    client = MagicMock()
    client.query.side_effect = ServiceUnavailableError()

    resolver = GraphEntityResolver(client=client, failure_cooldown_seconds=60.0)
    assert resolver.resolve("难产") == ()
    first_calls = client.query.call_count

    assert resolver.resolve("难产") == ()
    assert client.query.call_count == first_calls, "冷却期内不应每个问题都重打图谱"


def test_entity_names_retry_after_cooldown_expires() -> None:
    client = MagicMock()
    client.query.side_effect = ServiceUnavailableError()
    resolver = GraphEntityResolver(client=client, failure_cooldown_seconds=0.0)

    resolver.resolve("难产")
    first_calls = client.query.call_count
    resolver.resolve("难产")

    assert client.query.call_count > first_calls, "图谱恢复后应能自动重试（失败不固化）"


# ---------------- lifespan：应用退出释放服务资源 ----------------

def test_lifespan_closes_service_on_shutdown() -> None:
    class Stub:
        def __init__(self) -> None:
            self.close_calls = 0

        def ask(self, question: str) -> Answer:
            return Answer(text="ok", status=AnswerStatus.OK)

        def health(self) -> dict[str, bool]:
            return {"knowledge_graph": True, "documents": True, "llm": True, "cache": True}

        def close(self) -> None:
            self.close_calls += 1

    stub = Stub()
    app = create_app(service=stub, enable_rate_limit=False)

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200

    assert stub.close_calls == 1


# ---------------- 并发问答：不共享可变 Answer 实例 ----------------

class _NullSecondary:
    """L2 永远未命中：把并发场景收敛到 L1 进程内缓存。"""

    def get(self, key: str) -> Answer | None:
        return None

    def set(self, key: str, value: Answer) -> None:
        return None

    def ping(self) -> bool:
        return True


def test_concurrent_ask_does_not_share_mutable_answer_instances() -> None:
    fake = MagicMock()
    deps = QADependencies(
        kg=fake,
        documents=fake,
        llm=fake,
        cache=LayeredCacheAdapter(_NullSecondary()),
        reliability=fake,
        intent_fallback=fake,
        entity_hints=fake,
        kb_version_provider=lambda: "testkb",
    )
    deps.reliability.check = MagicMock(return_value=ReliabilityLevel.SUPPORTED)  # type: ignore[attr-defined]
    deps.entity_hints.resolve = MagicMock(return_value=())  # type: ignore[attr-defined]
    deps.intent_fallback.recognize = MagicMock(return_value=None)  # type: ignore[attr-defined]
    service = QAService(deps)

    results: list[Answer] = []
    lock = threading.Lock()

    def worker() -> None:
        answer = service.ask("你好")
        with lock:
            results.append(answer)

    _run_concurrently(worker, threads=8)

    assert len(results) == 8
    assert all("大健康" in a.text for a in results)
    assert len({id(a) for a in results}) == 8, "缓存命中必须返回独立实例，避免降级链就地改写串号"

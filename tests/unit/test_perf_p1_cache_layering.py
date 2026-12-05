"""P1 单测：L1 进程内缓存 + Redis 熔断（``CachePort`` 契约不变）。

覆盖点（对应用户确认的验收口径）：
- L1 命中不回源（Redis 不可用时重复问题仍能复用结果 → FR-028 真正生效）；
- L1 未命中回落 L2，命中后回填 L1；
- L1 存编码后的 JSON：取出的 ``Answer`` 不与缓存共享实例（避免跨请求串号）；
- L1 有 TTL 与容量上限（LRU 淘汰），不会无界增长；
- Redis 熔断：一次失败后冷却期内**完全不发起远端调用**（省掉每次 0.21s 的空等），
  冷却结束放行一次探测，成功即恢复；
- L2 任何异常都不向上传播（12.4），``ping()`` 如实反映 L2 状态（FR-030）；
- 组合根默认装配分层缓存，且 ``CachePort`` 签名未被改动。

纯单元测试：不连 Redis / Neo4j / Milvus，不加载模型，不读正式库。
"""

from __future__ import annotations

import time

import pytest

from config.settings import Settings
from contexts.medical_qa.composition import build_dependencies
from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.domain.ports import CachePort
from contexts.medical_qa.infrastructure.local_cache import LayeredCacheAdapter, LocalTtlCache
from contexts.medical_qa.infrastructure.redis_cache import RedisCacheAdapter

pytestmark = pytest.mark.unit


class _Secondary:
    """L2 替身：可配置返回值 / 抛错，并统计调用次数。"""

    def __init__(self, *, value: Answer | None = None, raise_on: str | None = None) -> None:
        self.value = value
        self.raise_on = raise_on
        self.gets = 0
        self.sets = 0
        self.pings = 0
        self.stored: dict[str, Answer] = {}

    def get(self, key: str) -> Answer | None:
        self.gets += 1
        if self.raise_on == "get":
            raise ConnectionError("no redis")
        return self.stored.get(key, self.value)

    def set(self, key: str, value: Answer) -> None:
        self.sets += 1
        if self.raise_on == "set":
            raise ConnectionError("no redis")
        self.stored[key] = value

    def ping(self) -> bool:
        self.pings += 1
        if self.raise_on == "ping":
            raise ConnectionError("no redis")
        return self.raise_on is None


# ---------------- L1 行为 ----------------

def test_l1_hit_never_touches_secondary():
    secondary = _Secondary()
    cache = LayeredCacheAdapter(secondary)
    cache.set("k", Answer.success("第一次回答"))

    got = cache.get("k")
    assert got is not None and got.text == "第一次回答"
    assert secondary.gets == 0, "L1 命中不得回源 Redis"
    assert cache.l1_hits == 1


def test_l1_miss_falls_back_to_l2_and_backfills():
    secondary = _Secondary(value=Answer.success("来自 Redis"))
    cache = LayeredCacheAdapter(secondary)

    assert cache.get("k").text == "来自 Redis"
    assert secondary.gets == 1 and cache.l2_hits == 1

    # 第二次直接命中 L1，不再回源
    assert cache.get("k").text == "来自 Redis"
    assert secondary.gets == 1 and cache.l1_hits == 1


def test_miss_is_counted_when_both_layers_empty():
    cache = LayeredCacheAdapter(_Secondary())
    assert cache.get("k") is None
    assert cache.misses == 1


def test_cached_answer_is_not_shared_between_requests():
    """L1 存 JSON：调用方就地修改 Answer 不会污染缓存（降级链会改字段）。"""
    cache = LayeredCacheAdapter(_Secondary())
    cache.set("k", Answer.success("原始文本"))

    first = cache.get("k")
    assert first is not None
    first.text = "被就地改坏"
    first.degraded = True

    second = cache.get("k")
    assert second is not None
    assert second.text == "原始文本"
    assert second.degraded is False


def test_l1_ttl_expiry():
    local = LocalTtlCache(max_entries=8, ttl_seconds=0.05)
    local.set("k", "v")
    assert local.get("k") == "v"
    time.sleep(0.12)  # Windows 睡眠精度约 15.6ms，留足余量避免抖动
    assert local.get("k") is None


def test_l1_lru_evicts_oldest_beyond_capacity():
    local = LocalTtlCache(max_entries=2, ttl_seconds=60)
    local.set("a", "1")
    local.set("b", "2")
    local.set("c", "3")
    assert len(local) == 2
    assert local.get("a") is None, "超出容量应淘汰最久未使用的条目"
    assert local.get("b") == "2" and local.get("c") == "3"


def test_disabled_l1_goes_straight_to_secondary():
    secondary = _Secondary()
    cache = LayeredCacheAdapter(secondary, enabled=False)
    cache.set("k", Answer.success("x"))
    cache.get("k")
    assert secondary.sets == 1 and secondary.gets == 1
    assert len(cache.local) == 0


# ---------------- 故障隔离与健康检查 ----------------

def test_broken_l2_get_and_set_are_swallowed():
    cache = LayeredCacheAdapter(_Secondary(raise_on="get"))
    assert cache.get("k") is None  # 不抛

    broken = LayeredCacheAdapter(_Secondary(raise_on="set"))
    broken.set("k", Answer.success("x"))  # 不抛


def test_ping_reflects_secondary_state():
    assert LayeredCacheAdapter(_Secondary()).ping() is True
    assert LayeredCacheAdapter(_Secondary(raise_on="ping")).ping() is False


def test_layered_adapter_satisfies_cache_port():
    assert isinstance(LayeredCacheAdapter(_Secondary()), CachePort)


# ---------------- Redis 熔断 ----------------

class _FlakyClient:
    """redis 客户端替身：前 ``fail_times`` 次调用抛错，之后成功。"""

    def __init__(self, fail_times: int = 10**9) -> None:
        self.fail_times = fail_times
        self.gets = 0
        self.sets = 0
        self.pings = 0
        self.data: dict[str, str] = {}

    def _maybe_fail(self) -> None:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise ConnectionError("no redis")

    def get(self, key: str):
        self.gets += 1
        self._maybe_fail()
        return self.data.get(key)

    def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.sets += 1
        self._maybe_fail()
        self.data[key] = value

    def ping(self) -> bool:
        self.pings += 1
        self._maybe_fail()
        return True


def test_breaker_skips_remote_calls_during_cooldown():
    client = _FlakyClient()
    adapter = RedisCacheAdapter(client=client, breaker_cooldown_seconds=30.0)

    assert adapter.get("k") is None          # 第一次失败 → 打开熔断
    assert adapter.breaker_is_open is True
    assert client.gets == 1

    # 冷却期内：get / set / ping 都不再发起远端调用（这就是省下来的 0.21s×2）
    for _ in range(3):
        assert adapter.get("k") is None
        adapter.set("k", Answer.success("x"))
        assert adapter.ping() is False
    assert client.gets == 1 and client.sets == 0 and client.pings == 0
    assert adapter.trip_count == 1


def test_breaker_cooldown_defaults_are_sane():
    """默认熔断 30s、L1 开启且有界——避免"随手改默认值把缓存关掉"的回归。"""
    settings = Settings(_env_file=None)
    assert settings.redis_breaker_cooldown_seconds == 30.0
    assert settings.local_cache_enabled is True
    assert settings.local_cache_max_entries >= 64


def test_breaker_recovers_after_cooldown():
    client = _FlakyClient(fail_times=1)
    adapter = RedisCacheAdapter(client=client, breaker_cooldown_seconds=0.05)

    assert adapter.get("k") is None                       # 第一次失败
    assert adapter.breaker_is_open is True
    # Windows 的 time.monotonic() 精度约 15.6ms：睡 60ms 时"经过时间"可能只被量化到
    # 46~62ms，贴着 50ms 冷却线会偶发仍处于熔断（实测偶发红）。留足余量再断言。
    time.sleep(0.2)
    assert adapter.breaker_is_open is False
    adapter.set("k", Answer.success("恢复写入"))
    assert client.sets == 1
    got = adapter.get("k")
    assert got is not None and got.text == "恢复写入"


def test_breaker_can_be_disabled_with_zero_cooldown():
    client = _FlakyClient()
    adapter = RedisCacheAdapter(client=client, breaker_cooldown_seconds=0.0)
    adapter.get("k")
    adapter.get("k")
    assert client.gets == 2, "cooldown=0 表示不熔断，每次都尝试"


# ---------------- 组合根装配 ----------------

def test_composition_wires_layered_cache_by_default():
    from config.settings import get_settings

    deps = build_dependencies()
    assert isinstance(deps.cache, LayeredCacheAdapter)
    assert isinstance(deps.cache.secondary, RedisCacheAdapter)
    assert deps.cache.local.max_entries == get_settings().local_cache_max_entries

"""进程内一级缓存（L1）+ 分层缓存适配器（``CachePort`` 实现）。

动机（本机实测）：
- 无 Redis 服务时，每次问答的 ``get`` + ``set`` 各阻塞一次
  ``socket_connect_timeout``（实测各 0.21s，合计约占单次问答 25% 耗时）；
- Redis 不可用时 ``CachePort`` 完全失效，重复问题仍要重跑检索 + LLM，
  FR-028「重复问题复用结果」实际没有生效。

方案：``LayeredCacheAdapter`` = 进程内 L1（零网络往返） + 原有 Redis 适配器（L2）。
- L1 命中直接返回，不访问 L2；
- L1 未命中再查 L2，命中则回填 L1；
- 写入同时落 L1 与 L2（L2 故障静默，由 ``RedisCacheAdapter`` 自身吞掉）；
- ``ping()`` 如实反映 L2（Redis）状态，健康检查语义不变（FR-030 / 12.4）。

约束：
- 只依赖 ``domain`` 与标准库，不 import fastapi / langgraph；
- ``CachePort`` 签名不变（``get`` / ``set`` / ``ping``），domain 层零感知；
- L1 存**编码后的 JSON 字符串**、读取时解码，避免跨请求共享可变 ``Answer``
  实例（降级链会就地修改 ``Answer`` 字段，共享对象会串号）。
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any

from config.logging_config import get_logger

from contexts.medical_qa.domain.entities import Answer

from .redis_cache import decode_answer, encode_answer

logger = get_logger(__name__)

__all__ = ["LocalTtlCache", "LayeredCacheAdapter", "DEFAULT_LOCAL_CACHE_MAX_ENTRIES"]

DEFAULT_LOCAL_CACHE_MAX_ENTRIES = 256


class LocalTtlCache:
    """进程内 TTL + LRU 缓存（线程安全、容量有界、值只存字符串）。"""

    def __init__(
        self,
        *,
        max_entries: int = DEFAULT_LOCAL_CACHE_MAX_ENTRIES,
        ttl_seconds: float = 300.0,
    ) -> None:
        self._max_entries = max(1, int(max_entries))
        # TTL 允许 0（等价于不缓存，便于测试）；生产由 CACHE_TTL_SECONDS 提供
        self._ttl = max(0.0, float(ttl_seconds))
        self._data: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._lock = threading.Lock()

    @property
    def max_entries(self) -> int:
        return self._max_entries

    def get(self, key: str) -> str | None:
        now = time.monotonic()
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return None
            expires_at, payload = item
            if expires_at <= now:
                self._data.pop(key, None)
                return None
            self._data.move_to_end(key)
            return payload

    def set(self, key: str, payload: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._data[key] = (now + self._ttl, payload)
            self._data.move_to_end(key)
            while len(self._data) > self._max_entries:
                self._data.popitem(last=False)

    def delete(self, key: str) -> None:
        with self._lock:
            self._data.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)


class LayeredCacheAdapter:
    """L1 进程内缓存 + L2 远端缓存（通常是 Redis）；任一故障都不阻断问答。"""

    def __init__(
        self,
        secondary: Any,
        *,
        max_entries: int = DEFAULT_LOCAL_CACHE_MAX_ENTRIES,
        ttl_seconds: float = 300.0,
        enabled: bool = True,
    ) -> None:
        self._secondary = secondary
        self._enabled = bool(enabled)
        self._local = LocalTtlCache(max_entries=max_entries, ttl_seconds=ttl_seconds)
        # 命中计数仅供观测：并发下自增可能少计几次，但不会影响缓存正确性，
        # 因此不加锁（避免把只读路径变成串行）。
        self.l1_hits = 0
        self.l2_hits = 0
        self.misses = 0

    def __repr__(self) -> str:
        return (
            f"LayeredCacheAdapter(enabled={self._enabled}, "
            f"l1_entries={len(self._local)}, secondary={type(self._secondary).__name__})"
        )

    @property
    def local(self) -> LocalTtlCache:
        return self._local

    @property
    def secondary(self) -> Any:
        return self._secondary

    def get(self, key: str) -> Answer | None:
        if self._enabled:
            cached = self._local.get(key)
            if cached is not None:
                answer = decode_answer(cached)
                if answer is not None:
                    self.l1_hits += 1
                    return answer
                self._local.delete(key)  # 脏数据：丢弃该条，继续查 L2
        try:
            answer = self._secondary.get(key)
        except Exception as exc:  # 兜底：缓存失败绝不能让问答报错
            logger.warning("L2 缓存读取异常，按未命中处理: %s", type(exc).__name__)
            answer = None
        if answer is None:
            self.misses += 1
            return None
        self.l2_hits += 1
        if self._enabled:
            try:
                self._local.set(key, encode_answer(answer))
            except Exception as exc:
                logger.debug("L1 回填失败: %s", type(exc).__name__)
        return answer

    def set(self, key: str, value: Answer) -> None:
        if self._enabled:
            try:
                self._local.set(key, encode_answer(value))
            except Exception as exc:
                logger.debug("L1 写入失败: %s", type(exc).__name__)
        try:
            self._secondary.set(key, value)
        except Exception as exc:
            logger.warning("L2 缓存写入异常，已忽略: %s", type(exc).__name__)

    def ping(self) -> bool:
        """健康检查如实反映 L2（Redis）状态；异常一律 ``False``，不抛。"""
        try:
            return bool(self._secondary.ping())
        except Exception:
            return False

    def close(self) -> None:
        """释放 L1 内容与 L2 连接；幂等、异常静默（由服务 ``close()`` 统一调用）。"""
        self._local.clear()
        close = getattr(self._secondary, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass

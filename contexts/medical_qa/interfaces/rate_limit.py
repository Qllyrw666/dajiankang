"""S6 接口层：进程内固定窗口轻量限流（用户裁决 S6 边界 3）。

定位：**接口保护**，与 FR-029「并发同问去重」是两件事。
- 本批只做「对 /api/v1/ask 的轻量限流」，不改 domain、不改任何端口签名；
- FR-029 并发去重仍按 S5 用户裁决保持「仅接口占位」，不在此实现 SETNX / 锁。

实现约束：
- 纯进程内、无外部依赖（不引入 Redis 计数，避免依赖故障反过来影响接口）；
- 线程安全（``threading.Lock``），按客户端 IP 分桶的固定窗口；
- 只保护 ``POST {api_prefix}/ask``；存活探针 /health、健康检查、文档等一律放行；
- 超限返回统一错误体（429 RATE_LIMITED）并带 ``Retry-After``，不泄露内部信息。
"""

from __future__ import annotations

import threading
import time
from typing import Any

from fastapi import Request

from contexts.medical_qa.interfaces.errors import error_response
from contexts.medical_qa.interfaces.schemas import ErrorCode

__all__ = ["FixedWindowLimiter", "RateLimitMiddleware"]


class FixedWindowLimiter:
    """线程安全的固定窗口计数器；``now`` 可注入以便确定性单测。"""

    def __init__(self, max_requests: int = 60, window_seconds: float = 60.0) -> None:
        self.max_requests = max(1, int(max_requests))
        self.window_seconds = max(0.001, float(window_seconds))
        self._lock = threading.Lock()
        self._buckets: dict[str, tuple[float, int]] = {}

    @property
    def bucket_count(self) -> int:
        with self._lock:
            return len(self._buckets)

    def allow(self, key: str, *, now: float | None = None) -> tuple[bool, int]:
        """返回 ``(是否放行, 建议重试秒数)``；超限时后者 > 0。"""
        current = time.monotonic() if now is None else float(now)
        with self._lock:
            start, count = self._buckets.get(key, (current, 0))
            if current - start >= self.window_seconds:
                start, count = current, 0
            if count >= self.max_requests:
                remaining = max(1, int(self.window_seconds - (current - start)) + 1)
                self._buckets[key] = (start, count)
                return False, remaining
            self._buckets[key] = (start, count + 1)
            # 防止长期运行下桶无限增长：过期桶顺手清理
            if len(self._buckets) > 4096:
                self._buckets = {
                    k: v for k, v in self._buckets.items()
                    if current - v[0] < self.window_seconds
                }
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


class RateLimitMiddleware:
    """纯 ASGI 中间件：只对受保护路径做限流，超限直接回统一错误体。"""

    def __init__(
        self,
        app: Any,
        *,
        limiter: FixedWindowLimiter,
        protected: frozenset[tuple[str, str]],
    ) -> None:
        self.app = app
        self.limiter = limiter
        self.protected = protected

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method") or "").upper()
        path = str(scope.get("path") or "")
        if (method, path) not in self.protected:
            await self.app(scope, receive, send)
            return

        client = scope.get("client")
        key = str(client[0]) if client else "unknown"
        allowed, retry_after = self.limiter.allow(key)
        if not allowed:
            response = error_response(
                ErrorCode.RATE_LIMITED,
                Request(scope),
                headers={"Retry-After": str(retry_after)},
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)

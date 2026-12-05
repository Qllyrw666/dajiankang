"""依赖健康探测适配器（A2）。

只探 **kg / documents / cache** 三个依赖；LLM 仅在显式 ``include_llm=True``
（运行环境页按需）时探测，采样线程一律不调，避免每 60s 一次外部计费调用。
"""

from __future__ import annotations

from typing import Any, Callable

from config.logging_config import get_logger

logger = get_logger(__name__)

__all__ = ["ServiceHealthProbe"]


class ServiceHealthProbe:
    """把问答服务上的端口 ``ping()`` 收敛成一个字典。

    ``provider`` 返回当前的问答服务（可能为 ``None``，例如懒装配失败）；
    任何异常都视为不可用，不向上抛 —— 健康探测本身不能成为故障源。
    """

    def __init__(self, provider: Callable[[], Any | None]) -> None:
        self._provider = provider

    def _ping(self, port: Any) -> bool:
        if port is None:
            return False
        fn = getattr(port, "ping", None)
        if not callable(fn):
            return False
        try:
            return bool(fn())
        except Exception:  # 探测失败即不可用，只记类型名
            logger.warning("依赖探测失败: %s", type(port).__name__)
            return False

    def probe(self, *, include_llm: bool = False) -> dict[str, bool]:
        service = self._provider()
        out = {"kg": False, "documents": False, "cache": False, "llm": False}
        if service is None:
            return out
        deps = getattr(service, "dependencies", None)
        if deps is not None:
            out["kg"] = self._ping(getattr(deps, "kg", None))
            out["documents"] = self._ping(getattr(deps, "documents", None))
            out["cache"] = self._ping(getattr(deps, "cache", None))
        if include_llm:
            health = getattr(service, "health", None)
            if callable(health):
                try:
                    snapshot = health() or {}
                    out["llm"] = bool(snapshot.get("llm", False))
                except Exception:
                    out["llm"] = False
        return out

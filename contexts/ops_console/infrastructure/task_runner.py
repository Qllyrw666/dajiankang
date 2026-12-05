"""任务执行车道（A3）：``ingest`` 与 ``job`` 各 1 个 worker。

- 两条独立 ``ThreadPoolExecutor``：离线评测（CPU 重）不会饿死入库，反之亦然；
- 线程自带 SQLite 连接（``threading.local``），不跨线程共享句柄；
- 提交失败不吞异常：由调用方（``TaskService``）把任务置 ``failed``。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from config.logging_config import get_logger

logger = get_logger(__name__)

__all__ = ["TaskRunner"]


class TaskRunner:
    """按车道串行执行（每车道 1 worker）。"""

    def __init__(self, *, max_workers: int = 1) -> None:
        self._executors: dict[str, ThreadPoolExecutor] = {
            "ingest": ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="ops-ingest"),
            "job": ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="ops-job"),
        }
        self._closed = False

    def submit(self, lane: str, fn: Callable[[], Any]) -> None:
        executor = self._executors.get(lane) or self._executors["job"]

        def _wrapped() -> None:
            try:
                fn()
            except Exception:  # 任务内部已兜底，这里只防空线程异常逃逸
                logger.error("任务线程未捕获异常", exc_info=True)

        executor.submit(_wrapped)

    def shutdown(self, *, wait: bool = False) -> None:
        if self._closed:
            return
        self._closed = True
        for executor in self._executors.values():
            executor.shutdown(wait=wait, cancel_futures=True)

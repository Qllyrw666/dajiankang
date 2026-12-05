"""健康采样线程（A2）。

- 单例、``daemon=True``、默认 60s；
- 只调 ``ObservabilityService.sample()``（内部只探 kg/documents/cache，不调 LLM ping）；
- ``stop()`` 置位并 ``join(timeout)``，避免 ``uvicorn --reload`` 下叠线程；
- 采样表保留 7 天：每 120 次采样（约 2 小时）清理一次，不额外起定时任务。
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from config.logging_config import get_logger

logger = get_logger(__name__)

__all__ = ["HealthSampler"]


class HealthSampler:
    """周期性采样器（线程）。"""

    def __init__(
        self,
        sample: Callable[[], Any],
        *,
        interval_seconds: float = 60.0,
        purge: Callable[[str], int] | None = None,
        retention_days: int = 7,
        purge_every: int = 120,
    ) -> None:
        self._sample = sample
        self._interval = max(float(interval_seconds), 1.0)
        self._purge = purge
        self._retention_days = retention_days
        self._purge_every = max(int(purge_every), 1)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._count = 0

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.alive:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="ops-health-sampler", daemon=True)
        self._thread.start()

    def stop(self, *, timeout: float = 2.0) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout)
        self._thread = None

    def _loop(self) -> None:
        # 先等一个周期：启动瞬间不采样，避免与预热抢资源
        while not self._stop.wait(self._interval):
            try:
                self._sample()
                self._count += 1
                if self._purge is not None and self._count % self._purge_every == 0:
                    cutoff = (datetime.now(timezone.utc) - timedelta(days=self._retention_days)).isoformat(
                        timespec="milliseconds"
                    ).replace("+00:00", "Z")
                    self._purge(cutoff)
            except Exception as exc:  # 采样失败不影响主进程，只记类型名
                logger.warning("健康采样失败: %s", type(exc).__name__)

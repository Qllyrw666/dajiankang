"""维护态（A3）：入库 / 重建索引期间，``POST /api/v1/ask`` 返回 503。

设计：
- 进程内单例（``app.state.ops.maintenance``），线程安全；
- 只有**真正持有入库锁**的任务才允许置位；``deactivate`` 幂等，且只清自己的 task_id，
  避免两个任务互相清标志；
- 快照含 ``active/task_id/since``，供 ``overview`` 与前端横幅使用。
"""

from __future__ import annotations

import threading
from typing import Any

from contexts.ops_console.domain.clock import now_iso

__all__ = ["MaintenanceState"]


class MaintenanceState:
    """维护态标志（进程内）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._task_id: str | None = None
        self._since: str | None = None

    @property
    def active(self) -> bool:
        with self._lock:
            return self._task_id is not None

    def activate(self, task_id: str) -> None:
        with self._lock:
            self._task_id = task_id
            self._since = now_iso()

    def deactivate(self, task_id: str | None = None) -> None:
        with self._lock:
            if task_id is not None and self._task_id not in (None, task_id):
                return
            self._task_id = None
            self._since = None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {"active": self._task_id is not None, "task_id": self._task_id, "since": self._since}

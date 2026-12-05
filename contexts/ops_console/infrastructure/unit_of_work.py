"""工作单元（``UnitOfWorkPort`` 实现）：唯一事务入口。

``run(fn)`` 在一个 ``BEGIN IMMEDIATE`` 事务里执行 ``fn(tx)``；
``fn`` 抛异常即整体回滚 —— 这就是「审计失败即操作失败」的实现方式。
"""

from __future__ import annotations

from typing import Any, Callable

from contexts.ops_console.infrastructure.sqlite_db import OpsDatabase

__all__ = ["OpsUnitOfWork"]


class OpsUnitOfWork:
    """把 :class:`OpsDatabase` 的 ``with_tx()`` 暴露为端口。"""

    def __init__(self, db: OpsDatabase) -> None:
        self._db = db

    def run(self, fn: Callable[[Any], Any]) -> Any:
        with self._db.with_tx() as tx:
            return fn(tx)

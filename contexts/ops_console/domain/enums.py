"""ops_console 领域枚举（A0 骨架）。

取值来自冻结方案，后续阶段只增不改：
- :class:`Role`：账号角色（员工端三值：admin / maintainer / employee）；
- :class:`TaskStatus`：任务状态机（queued → running → succeeded/failed/canceled/interrupted）；
- :class:`TaskLane`：双车道（ingest 1 worker / job 1 worker）；
- :class:`TaskType`：任务类型（maintainer 仅允许 graph_check / eval_offline）。
"""

from __future__ import annotations

from enum import Enum

__all__ = ["Role", "TaskLane", "TaskStatus", "TaskType"]


class Role(str, Enum):
    """账号角色。"""

    ADMIN = "admin"
    MAINTAINER = "maintainer"
    EMPLOYEE = "employee"


class TaskStatus(str, Enum):
    """任务状态机。"""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELED = "canceled"
    INTERRUPTED = "interrupted"


class TaskLane(str, Enum):
    """任务车道：ingest 车道 1 worker（ingest / reindex），job 车道 1 worker（eval_offline / graph_check）。"""

    INGEST = "ingest"
    JOB = "job"


class TaskType(str, Enum):
    """任务类型。"""

    INGEST = "ingest"
    REINDEX = "reindex"
    EVAL_OFFLINE = "eval_offline"
    GRAPH_CHECK = "graph_check"

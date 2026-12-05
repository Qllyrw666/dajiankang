"""A3 任务用例：状态机 + 幂等键 + 检查点取消 + 重启恢复。

冻结语义：
- 状态机 ``queued → running → succeeded / failed / canceled / interrupted``；
- ``cancel`` 只写 ``cancel_requested_at``；真正迁移发生在检查点
  （解析后 / embed 后 / 每批 insert 之间 / 写 manifest 前）；
- **进入破坏性阶段（``checkpoint=inserting``）后 ``cancel`` 返回 409**：
  ``DocumentStore.ingest`` 是先删后插，删完中断会留下不可解释的中间态；
- 幂等键 ``sha256(type + canonical(params))``，5 分钟窗口内复用 ``queued/running/succeeded``；
- 重启时 ``queued`` 与 ``running`` **一并**置 ``interrupted``（内存队列已丢）。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

from contexts.ops_console.domain.clock import now_iso
from contexts.ops_console.domain.enums import Role, TaskLane, TaskStatus, TaskType
from contexts.ops_console.domain.errors import ConflictError, NotFoundError, PermissionDenied
from contexts.ops_console.domain.models import AuditEntry
from contexts.ops_console.domain.policy import can_run_task

__all__ = ["TaskCanceled", "TaskHandle", "TaskService", "compute_idem_key"]

#: 幂等窗口（分钟）
IDEM_WINDOW_MINUTES = 5

#: 进入后禁止取消的检查点
_DESTRUCTIVE_CHECKPOINTS = frozenset({"inserting", "manifest"})


class TaskCanceled(Exception):
    """任务在检查点处被取消（不是错误，状态落 ``canceled``）。"""


def compute_idem_key(task_type: str, params: Mapping[str, Any]) -> str:
    """幂等键：类型 + 规范化参数（排序键、紧凑 JSON）。"""
    payload = json.dumps(params or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(f"{task_type}:{payload}".encode("utf-8")).hexdigest()


def _minutes_ago(minutes: int) -> str:
    return (
        (datetime.now(timezone.utc) - timedelta(minutes=minutes))
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


@dataclass
class TaskHandle:
    """运行中的任务句柄：检查点、进度、事件。"""

    service: "TaskService"
    task_id: str
    _cancel_requested: bool = False

    def _row(self) -> dict[str, Any]:
        row = self.service.get(self.task_id)
        if row is None:
            raise NotFoundError("任务不存在。")
        return row

    def checkpoint(self, name: str) -> None:
        """写检查点；若已被请求取消且当前不在破坏性阶段，则抛 :class:`TaskCanceled`。"""
        self.service.uow.run(lambda tx: self.service.store.update(tx, self.task_id, checkpoint=name))
        row = self._row()
        if row.get("cancel_requested_at") and name not in _DESTRUCTIVE_CHECKPOINTS:
            raise TaskCanceled()

    def destructive_started(self, name: str = "inserting") -> None:
        """进入删除/写入阶段：此后取消一律 409。"""
        self.checkpoint(name)

    def progress(self, percent: int) -> None:
        value = max(0, min(100, int(percent)))
        self.service.uow.run(lambda tx: self.service.store.update(tx, self.task_id, progress=value))

    def event(self, event: str, detail: Mapping[str, Any] | None = None, *, level: str = "info") -> None:
        ts = now_iso()
        self.service.uow.run(
            lambda tx: self.service.store.append_event(tx, self.task_id, event, detail, level=level, ts=ts)
        )

    def raise_if_canceled(self) -> None:
        row = self._row()
        if row.get("cancel_requested_at") and row.get("checkpoint") not in _DESTRUCTIVE_CHECKPOINTS:
            raise TaskCanceled()


class TaskService:
    """任务用例（创建 / 查询 / 取消 / 执行包装）。"""

    def __init__(self, *, store: Any, uow: Any, runner: Any, audit: Any) -> None:
        self.store = store
        self.uow = uow
        self.runner = runner
        self.audit = audit

    # ------------------------------------------------------------------ 查询

    def get(self, task_id: str) -> dict[str, Any] | None:
        return self.store.get(task_id)

    def list_tasks(self, **kwargs: Any) -> tuple[list[dict[str, Any]], int]:
        return self.store.list_tasks(**kwargs)

    def events(self, task_id: str, after_seq: int = 0) -> list[dict[str, Any]]:
        if self.store.get(task_id) is None:
            raise NotFoundError("任务不存在。")
        return self.store.events_after(task_id, after_seq)

    def active_count(self) -> int:
        return self.store.count_active()

    # ------------------------------------------------------------------ 创建

    def create(
        self,
        *,
        task_type: TaskType,
        params: Mapping[str, Any],
        actor: Mapping[str, Any],
        request_id: str | None,
        run: Callable[[TaskHandle], Any],
        reason: str | None = None,
    ) -> dict[str, Any]:
        """创建并提交任务；返回 ``{task_id, status, deduped}``。"""
        role = actor.get("role")
        role_value = role if isinstance(role, Role) else Role(str(role))
        if not can_run_task(role_value, task_type):
            raise PermissionDenied(f"当前账号不允许发起任务：{task_type.value}")

        idem = compute_idem_key(task_type.value, params)
        existing = self.store.find_recent_idem(idem, since=_minutes_ago(IDEM_WINDOW_MINUTES))
        if existing is not None and existing.get("status") in {"queued", "running", "succeeded"}:
            return {"task_id": str(existing["id"]), "status": str(existing["status"]), "deduped": True}

        task_id = uuid.uuid4().hex
        created_at = now_iso()
        lane = TaskLane.INGEST.value if task_type in {TaskType.INGEST, TaskType.REINDEX} else TaskLane.JOB.value
        task = {
            "id": task_id,
            "type": task_type.value,
            "lane": lane,
            "status": TaskStatus.QUEUED.value,
            "params": dict(params),
            "idem_key": idem,
            "created_by": actor.get("id"),
            "created_at": created_at,
            "progress": 0,
            "request_id": request_id,
        }

        def _tx(tx: Any) -> None:
            self.store.create(tx, task)
            self.audit.record(
                tx,
                AuditEntry(
                    action=f"task:{task_type.value}",
                    resource="task",
                    auth_method=str(actor.get("auth_method") or "cookie"),
                    actor_id=actor.get("id"),
                    actor_username=actor.get("username"),
                    role=str(role_value),
                    target=task_id,
                    after={"type": task_type.value, "params": dict(params)},
                    reason=reason,
                    ip=actor.get("ip"),
                    ua=actor.get("ua"),
                    request_id=request_id,
                    ts=created_at,
                ).to_payload(),
            )

        self.uow.run(_tx)
        self.runner.submit(lane, lambda: self._execute(task_id, run))
        return {"task_id": task_id, "status": TaskStatus.QUEUED.value, "deduped": False}

    # ------------------------------------------------------------------ 执行

    def _execute(self, task_id: str, run: Callable[[TaskHandle], Any]) -> None:
        row = self.store.get(task_id)
        if row is None or row.get("status") == TaskStatus.CANCELED.value:
            return
        started_at = now_iso()
        self.uow.run(
            lambda tx: self.store.update(
                tx, task_id, status=TaskStatus.RUNNING.value, started_at=started_at
            )
        )
        handle = TaskHandle(service=self, task_id=task_id)
        self._append_event(task_id, "started", {"type": row.get("type")})
        try:
            result = run(handle)
        except TaskCanceled:
            self.uow.run(
                lambda tx: self.store.update(
                    tx, task_id, status=TaskStatus.CANCELED.value, finished_at=now_iso()
                )
            )
            self._append_event(task_id, "canceled", level="warn")
            return
        except Exception as exc:  # 不把内部堆栈写进库，只留类型名与安全文案
            message = str(exc)[:300] if str(exc) else type(exc).__name__
            error_name = type(exc).__name__
            self.uow.run(
                lambda tx: self.store.update(
                    tx,
                    task_id,
                    status=TaskStatus.FAILED.value,
                    finished_at=now_iso(),
                    error_code=error_name,
                    error_message=message,
                )
            )
            self._append_event(task_id, "failed", {"error": type(exc).__name__}, level="error")
            return

        payload = result if isinstance(result, Mapping) else {"result": result}
        result_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))[:20000]
        self.uow.run(
            lambda tx: self.store.update(
                tx,
                task_id,
                status=TaskStatus.SUCCEEDED.value,
                finished_at=now_iso(),
                progress=100,
                result_json=result_json,
            )
        )
        self._append_event(task_id, "succeeded", {"summary": _summarize(payload)})

    def _append_event(
        self, task_id: str, event: str, detail: Mapping[str, Any] | None = None, *, level: str = "info"
    ) -> None:
        ts = now_iso()
        self.uow.run(lambda tx: self.store.append_event(tx, task_id, event, detail, level=level, ts=ts))

    # ------------------------------------------------------------------ 取消

    def cancel(self, task_id: str, *, actor: Mapping[str, Any], request_id: str | None) -> dict[str, Any]:
        row = self.store.get(task_id)
        if row is None:
            raise NotFoundError("任务不存在。")
        status = str(row.get("status"))
        if status not in {TaskStatus.QUEUED.value, TaskStatus.RUNNING.value}:
            raise ConflictError("任务已结束，无需取消。")
        if str(row.get("checkpoint") or "") in _DESTRUCTIVE_CHECKPOINTS:
            raise ConflictError("任务已进入写入阶段，不可取消；请等待完成或检查库状态。")
        ts = now_iso()
        destructive = False

        def _tx(tx: Any) -> None:
            self.store.update(tx, task_id, cancel_requested_at=ts)
            if status == TaskStatus.QUEUED.value:
                self.store.update(
                    tx, task_id, status=TaskStatus.CANCELED.value, finished_at=ts,
                    error_message="排队中被取消",
                )
            self.audit.record(
                tx,
                AuditEntry(
                    action="task:cancel",
                    resource="task",
                    auth_method=str(actor.get("auth_method") or "cookie"),
                    actor_id=actor.get("id"),
                    actor_username=actor.get("username"),
                    role=str(actor.get("role") or ""),
                    target=task_id,
                    reason=None,
                    ip=actor.get("ip"),
                    ua=actor.get("ua"),
                    request_id=request_id,
                    ts=ts,
                ).to_payload(),
            )

        self.uow.run(_tx)
        self._append_event(task_id, "cancel_requested", level="warn")
        return {"task_id": task_id, "cancel_requested_at": ts, "destructive": destructive}

    # ------------------------------------------------------------------ 重启恢复

    def recover_interrupted(self) -> int:
        return self.store.mark_interrupted(ts=now_iso())


def _summarize(payload: Mapping[str, Any]) -> dict[str, Any]:
    """事件里的摘要：只留计数类字段，避免把大段文本写进事件表。"""
    keys = ("written_chunks", "parsed_chunks", "document_count", "mismatch", "report", "count")
    return {key: payload[key] for key in keys if key in payload}

"""运维侧入库互斥锁适配（``IngestLockPort`` 实现）。

为什么这里再实现一遍：跨上下文只允许 ``ops_console`` 依赖
``contexts.medical_qa.domain`` 与共享契约（schemas / errors），
**不得** import ``contexts.medical_qa.infrastructure``——包括它的 ``ingest_lock``。
两侧实现锁的是**同一个文件**（``Settings.ingest_lock_path``，默认
``runtime/ingest.lock``），OS 级文件锁天然跨进程、跨实现，因此 CLI 与后台仍互斥。

语义与 CLI 侧保持一致：非阻塞、占用即 ``IngestBusyError("已有入库/重建任务在运行")``。
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from config.logging_config import get_logger
from config.settings import get_settings

logger = get_logger(__name__)

__all__ = ["BUSY_MESSAGE", "IngestBusyError", "acquire_ingest_lock"]

BUSY_MESSAGE = "已有入库/重建任务在运行"

_PLACEHOLDER = b"\0"


class IngestBusyError(RuntimeError):
    """已有入库 / 重建任务在运行；非阻塞获取失败时抛出。"""


def _lock(fh: Any) -> bool:
    if os.name == "nt":
        import msvcrt

        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl

    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(fh: Any) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:  # pragma: no cover - 句柄关闭兜底
        logger.debug("运维侧入库锁释放失败（忽略）")


@contextmanager
def acquire_ingest_lock(path: Path | str | None = None) -> Iterator[Path]:
    """非阻塞获取入库互斥锁；默认锁 ``Settings.ingest_lock_path``。"""
    target = Path(path) if path is not None else Path(get_settings().ingest_lock_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fh = target.open("a+b")
    try:
        if target.stat().st_size == 0:
            fh.write(_PLACEHOLDER)
            fh.flush()
        if not _lock(fh):
            raise IngestBusyError(BUSY_MESSAGE)
        try:
            yield target
        finally:
            _unlock(fh)
    finally:
        fh.close()

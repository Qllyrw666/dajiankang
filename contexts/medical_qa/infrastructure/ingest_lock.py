"""入库 / 重建互斥锁（跨进程）：CLI 与管理后台共用 ``runtime/ingest.lock``。

为什么是文件锁而不是进程内标志：CLI（``scripts/ingest.py``）与在线服务是两个
进程，进程内标志挡不住「后台正在入库时有人跑 CLI」。OS 级文件锁天然跨进程，
且在同一进程内用**不同句柄**再锁同一区域同样会失败，因此也能防住本进程的重入。

语义：
- **非阻塞**：拿不到立刻抛 :class:`IngestBusyError`，不排队、不等待；
- Windows 用 ``msvcrt.locking``（``LK_NBLCK`` 锁 1 字节），POSIX 用 ``fcntl.flock``
  （``LOCK_EX | LOCK_NB``）；
- 锁文件本身不承载状态（内容恒为 1 字节占位），释放即解锁，进程崩溃由 OS 回收。
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from config.logging_config import get_logger
from config.settings import PROJECT_ROOT

logger = get_logger(__name__)

__all__ = [
    "BUSY_MESSAGE",
    "DEFAULT_INGEST_LOCK_PATH",
    "IngestBusyError",
    "acquire_ingest_lock",
]

#: 锁文件默认路径（CLI 与后台共用；可用 ``Settings.ingest_lock_path`` 覆盖）。
DEFAULT_INGEST_LOCK_PATH = PROJECT_ROOT / "runtime" / "ingest.lock"

#: 拿不到锁时的唯一对外文案（不含内部细节）。
BUSY_MESSAGE = "已有入库/重建任务在运行"

_PLACEHOLDER = b"\0"


class IngestBusyError(RuntimeError):
    """已有入库 / 重建任务在运行；非阻塞获取失败时抛出。"""


def _lock(fh: Any) -> bool:
    """对当前句柄加非阻塞独占锁；成功返回 True，被占用返回 False。"""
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
    except OSError:  # 解锁失败由句柄关闭兜底
        logger.debug("入库锁释放失败（忽略）")


@contextmanager
def acquire_ingest_lock(path: Path | str | None = None) -> Iterator[Path]:
    """非阻塞获取入库互斥锁；被占用时抛 :class:`IngestBusyError`。

    用法::

        with acquire_ingest_lock():
            ...  # 入库 / 重建
    """
    target = Path(path) if path is not None else DEFAULT_INGEST_LOCK_PATH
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

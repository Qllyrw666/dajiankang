"""D-R1：依赖健康探测（并行 + 每依赖独立超时）。

背景：``QAService.health()`` 原先串行调用四个依赖的 ``ping()``，而 LLM ping 是真实
HTTP 调用（吃满 ``llm_timeout_seconds``，本机曾配 60s）、Neo4j 建连上限 30s。
一次探针就可能挂住 65s，且 ``await asyncio.wait_for`` 只能放弃等待、**无法终止
正在跑的线程**，僵尸探测会占满 ``asyncio.to_thread`` 的默认线程池，把 ``/ask``
一起饿死。

本模块的约束：
- **daemon 线程**：不阻塞解释器退出（普通 ``ThreadPoolExecutor`` 会在退出时 join）；
- **每个依赖一个单槽**：某依赖上一次探测还没结束，就直接判不可用，不排队、不新建
  线程，线程总数恒定（最多 4 个）；
- 并行发起，逐项 ``join(timeout)``，超时项记 ``False``；
- 任何异常都记 ``False``，绝不向上抛（12.5：健康检查不得阻断服务）。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping

__all__ = ["probe_all", "active_slots", "run_with_timeout"]

_LOCK = threading.Lock()
_THREADS: dict[str, threading.Thread] = {}
_RESULTS: dict[str, bool] = {}


def _start(name: str, ping: Callable[[], bool]) -> threading.Thread | None:
    """在 name 的单槽里启动探测；槽位忙时返回 None（本轮直接判不可用）。"""
    with _LOCK:
        running = _THREADS.get(name)
        if running is not None and running.is_alive():
            return None
        _RESULTS[name] = False

        def _run() -> None:
            try:
                _RESULTS[name] = bool(ping())
            except Exception:  # 单项失败不得影响其他项
                _RESULTS[name] = False

        thread = threading.Thread(target=_run, daemon=True, name=f"health-ping-{name}")
        _THREADS[name] = thread
        thread.start()
        return thread


def probe_all(checks: Mapping[str, Callable[[], bool]], timeout: float) -> dict[str, bool]:
    """并行探测全部依赖，返回 ``{name: bool}``；单项超时/异常/槽位忙一律判 ``False``。

    所有依赖共享同一个截止时间（不是每个 join 各等 ``timeout``，否则总耗时会被
    依赖个数放大成 N×timeout）。
    """
    budget = max(0.0, float(timeout))
    deadline = time.monotonic() + budget
    started = {name: _start(name, ping) for name, ping in checks.items()}

    results: dict[str, bool] = {}
    for name, thread in started.items():
        if thread is None:
            results[name] = False
            continue
        remaining = max(0.0, deadline - time.monotonic())
        thread.join(remaining)
        with _LOCK:
            results[name] = False if thread.is_alive() else bool(_RESULTS.get(name, False))
    return results


def active_slots() -> dict[str, bool]:
    """当前仍在运行的探测槽位（供测试断言「忙槽不新建线程」）。"""
    with _LOCK:
        return {name: thread.is_alive() for name, thread in _THREADS.items()}


def run_with_timeout(fn: Callable[[], dict[str, bool]], timeout: float) -> dict[str, bool] | None:
    """在 daemon 线程里执行 ``fn``，最多等 ``timeout`` 秒；超时返回 ``None``。

    注意：``asyncio.wait_for`` 取消不了正在运行的线程（``to_thread`` 的 future
    无法被真正取消），超时后仍会等线程结束。因此真正的「有界返回」必须靠
    daemon 线程 + Event 等待，超时后直接放弃结果（线程为 daemon，不阻塞退出）。
    """
    box: dict[str, object] = {}
    done = threading.Event()

    def _run() -> None:
        try:
            box["value"] = fn()
        except Exception:
            box["error"] = True
        finally:
            done.set()

    worker = threading.Thread(target=_run, daemon=True, name="health-total")
    worker.start()
    if not done.wait(max(0.0, float(timeout))):
        return None
    if "error" in box:
        raise RuntimeError("health check failed")
    value = box.get("value")
    return value if isinstance(value, dict) else None

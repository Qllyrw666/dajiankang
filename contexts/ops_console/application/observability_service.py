"""A2/A5 只读观测应用服务。

职责：把「健康采样 + 小时指标 + 错误流水 + 版本信息」收敛成接口层可直接返回的字典/模型；
不直接访问 HTTP、不拼错误体、不写日志（除了探测失败的类型名）。

口径（与 ``domain/schema_contract`` 一致）：
- 依赖：``kg`` / ``documents`` 为必需，``cache`` 可选；三者皆不可用 → ``unavailable``；
- 指标：``ok_count + degraded_count + error_count = ask_count``（互斥分类）；
- 采样：只探 kg/documents/cache，**不调 LLM ping**；
- 手动探测：10s 冷却 + 单飞（同一时刻只有一次真实探测）。
"""

from __future__ import annotations

import platform
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

from contexts.ops_console.domain.clock import now_iso

__all__ = ["ObservabilityService", "WINDOW_SECONDS", "RANGE_HOURS"]

#: 健康历史窗口 → 秒
WINDOW_SECONDS: dict[str, int] = {"24h": 24 * 3600, "7d": 7 * 24 * 3600}

#: 指标区间 → 小时
RANGE_HOURS: dict[str, int] = {"24h": 24, "7d": 7 * 24, "30d": 30 * 24}

#: 手动探测冷却（秒）
PROBE_COOLDOWN_SECONDS = 10.0

#: 依赖矩阵说明（不可用时给运维可读原因，不含连接串）
_DEPENDENCY_META: tuple[tuple[str, bool, str], ...] = (
    ("kg", True, "Neo4j 只读图谱；必需"),
    ("documents", True, "Milvus Lite 文献库；必需"),
    ("cache", False, "Redis 缓存；不可用时降级直查"),
    ("llm", False, "大模型；按需探测，不参与采样"),
)


def _window_start(window: str) -> str:
    seconds = WINDOW_SECONDS.get(window, WINDOW_SECONDS["24h"])
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _range_start(hours: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _p95(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(0.95 * (len(ordered) - 1)))))
    return float(ordered[index])


class ObservabilityService:
    """只读观测服务。依赖均以可调用对象/鸭子类型注入，便于测试替身。"""

    def __init__(
        self,
        *,
        settings: Any,
        store: Any,
        probe: Any,
        maintenance: Callable[[], Mapping[str, Any]],
        active_tasks: Callable[[], int],
        manifest: Callable[[], Mapping[str, Any]],
        kb_version: Callable[[], str],
        pipeline_version: str,
        app_version: str = "0.2.0",
        warmup_report: Callable[[], Any | None] | None = None,
    ) -> None:
        self._settings = settings
        self._store = store
        self._probe = probe
        self._maintenance = maintenance
        self._active_tasks = active_tasks
        self._manifest = manifest
        self._kb_version = kb_version
        self._pipeline_version = pipeline_version
        self._app_version = app_version
        self._warmup_report = warmup_report or (lambda: None)
        self._probe_lock = threading.Lock()
        self._last_probe_at = 0.0
        self._last_probe: tuple[dict[str, bool], float] | None = None
        self._started_at = time.time()

    # ------------------------------------------------------------------ 健康

    def _probe_dependencies(self, *, include_llm: bool = False) -> tuple[dict[str, bool], float]:
        started = time.perf_counter()
        try:
            result = dict(self._probe.probe(include_llm=include_llm)) if self._probe is not None else {}
        except Exception:
            result = {}
        result.setdefault("kg", False)
        result.setdefault("documents", False)
        result.setdefault("cache", False)
        result.setdefault("llm", False)
        latency = round((time.perf_counter() - started) * 1000.0, 3)
        return {key: bool(value) for key, value in result.items()}, latency

    @staticmethod
    def _status_of(deps: Mapping[str, bool]) -> str:
        required = [bool(deps.get("kg")), bool(deps.get("documents"))]
        if all(required):
            return "ok"
        if any(required) or bool(deps.get("cache")):
            return "degraded"
        return "unavailable"

    def current_health(self) -> dict[str, Any]:
        """实时探测（不写采样表）：``/health/current`` 用。"""
        deps, latency = self._probe_dependencies()
        return {
            "ts": now_iso(),
            "status": self._status_of(deps),
            "kg": deps["kg"],
            "documents": deps["documents"],
            "cache": deps["cache"],
            "latency_ms": latency,
        }

    def manual_probe(self) -> dict[str, Any]:
        """10s 冷却 + 单飞：冷却期内直接返回上次结果并标 ``cached=True``。"""
        now = time.monotonic()
        if self._last_probe is not None and now - self._last_probe_at < PROBE_COOLDOWN_SECONDS:
            deps, latency = self._last_probe
            return {
                "cached": True,
                "cooldown_seconds": round(PROBE_COOLDOWN_SECONDS - (now - self._last_probe_at), 3),
                "result": {
                    "ts": now_iso(),
                    "status": self._status_of(deps),
                    "kg": deps["kg"],
                    "documents": deps["documents"],
                    "cache": deps["cache"],
                    "latency_ms": latency,
                },
            }
        if not self._probe_lock.acquire(blocking=False):
            # 已有探测在跑：退化为读最近一次采样
            latest = self._store.latest_health() or self.current_health()
            return {
                "cached": True,
                "cooldown_seconds": 0.0,
                "result": {
                    "ts": latest.get("ts", now_iso()),
                    "status": latest.get("status", "degraded"),
                    "kg": bool(latest.get("kg")),
                    "documents": bool(latest.get("documents")),
                    "cache": bool(latest.get("cache")),
                    "latency_ms": latest.get("latency_ms"),
                },
            }
        try:
            deps, latency = self._probe_dependencies()
            self._last_probe = (deps, latency)
            self._last_probe_at = time.monotonic()
            result = {
                "ts": now_iso(),
                "status": self._status_of(deps),
                "kg": deps["kg"],
                "documents": deps["documents"],
                "cache": deps["cache"],
                "latency_ms": latency,
            }
            return {"cached": False, "cooldown_seconds": PROBE_COOLDOWN_SECONDS, "result": result}
        finally:
            self._probe_lock.release()

    def sample(self) -> dict[str, Any]:
        """采样一次并落库（供采样线程与测试调用）。"""
        deps, latency = self._probe_dependencies()
        row = {
            "ts": now_iso(),
            "kg": deps["kg"],
            "documents": deps["documents"],
            "cache": deps["cache"],
            "status": self._status_of(deps),
            "latency_ms": latency,
        }
        self._store.add_health_sample(**row)
        return row

    def health_history(self, window: str = "24h") -> dict[str, Any]:
        key = window if window in WINDOW_SECONDS else "24h"
        rows = self._store.health_samples(since=_window_start(key))
        return {
            "window": key,
            "samples": [
                {
                    "ts": row["ts"],
                    "status": row["status"],
                    "kg": bool(row["kg"]),
                    "documents": bool(row["documents"]),
                    "cache": bool(row["cache"]),
                    "latency_ms": row.get("latency_ms"),
                }
                for row in rows
            ],
        }

    # ------------------------------------------------------------------ 视图

    def overview(self) -> dict[str, Any]:
        latest = self._store.latest_health()
        if latest is None:
            health = self.current_health()
            deps = {
                "kg": bool(health["kg"]),
                "documents": bool(health["documents"]),
                "cache": bool(health["cache"]),
                "llm": False,
            }
        else:
            health = latest
            deps = {
                "kg": bool(latest["kg"]),
                "documents": bool(latest["documents"]),
                "cache": bool(latest["cache"]),
                "llm": False,
            }
        hours = self._store.metric_hours(since=_range_start(24))
        ask = sum(int(item["ask_count"]) for item in hours)
        errors = sum(int(item["error_count"]) for item in hours)
        degraded = sum(int(item["degraded_count"]) for item in hours)
        p95 = max((item["p95_ms"] for item in hours if item.get("p95_ms") is not None), default=None)
        return {
            "maintenance": dict(self._maintenance()),
            "health": health.get("status", "degraded"),
            "dependencies": deps,
            "ask_count_24h": ask,
            "error_count_24h": errors,
            "degraded_count_24h": degraded,
            "p95_ms_24h": float(p95) if p95 is not None else None,
            "active_tasks": int(self._active_tasks()),
        }

    def dependency_matrix(self) -> list[dict[str, Any]]:
        deps, _ = self._probe_dependencies(include_llm=True)
        out: list[dict[str, Any]] = []
        for name, required, note in _DEPENDENCY_META:
            out.append(
                {
                    "name": name,
                    "required": required,
                    "available": bool(deps.get(name)),
                    "note": note,
                }
            )
        return out

    def runtime_info(self) -> dict[str, Any]:
        import os

        report = self._warmup_report()
        warmup = {
            "enabled": bool(getattr(self._settings, "warmup_on_startup", False)),
            "done": bool(getattr(report, "done", False)),
            "report": (
                {
                    "steps": [
                        {
                            "name": getattr(step, "name", ""),
                            "ok": bool(getattr(step, "ok", False)),
                            "elapsed_ms": getattr(step, "elapsed_ms", None),
                            "skipped": bool(getattr(step, "skipped", False)),
                        }
                        for step in getattr(report, "steps", [])
                    ]
                }
                if report is not None
                else None
            ),
        }
        return {
            "app_name": str(getattr(self._settings, "app_name", "智能问答系统")),
            "app_env": str(getattr(self._settings, "app_env", "dev")),
            "app_version": self._app_version,
            "python_version": platform.python_version(),
            "pid": os.getpid(),
            "process_start_at": datetime.fromtimestamp(self._started_at, timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "uptime_seconds": round(time.time() - self._started_at, 1),
            "dependency_matrix": self.dependency_matrix(),
            "warmup": warmup,
            "documents_root": str(getattr(self._settings, "documents_root", "")),
            "milvus_collection": str(getattr(self._settings, "milvus_collection", "")),
            "kb_version": self._kb_version(),
        }

    def metrics(self, range_key: str = "24h") -> dict[str, Any]:
        hours_count = RANGE_HOURS.get(range_key, 24)
        rows = self._store.metric_hours(since=_range_start(hours_count))
        ask = sum(int(item["ask_count"]) for item in rows)
        errors = sum(int(item["error_count"]) for item in rows)
        degraded = sum(int(item["degraded_count"]) for item in rows)
        ok = sum(int(item["ok_count"]) for item in rows)
        hits = sum(int(item["cache_hit_count"]) for item in rows)
        p50 = max((item["p50_ms"] for item in rows if item.get("p50_ms") is not None), default=None)
        p95 = max((item["p95_ms"] for item in rows if item.get("p95_ms") is not None), default=None)
        reliability: dict[str, int] = {}
        sources: dict[str, int] = {}
        for item in rows:
            for key, value in (item.get("reliability") or {}).items():
                reliability[str(key)] = reliability.get(str(key), 0) + int(value)
            for key, value in (item.get("sources") or {}).items():
                sources[str(key)] = sources.get(str(key), 0) + int(value)
        return {
            "range": range_key if range_key in RANGE_HOURS else "24h",
            "hours": [
                {
                    "hour": item["hour"],
                    "ask_count": int(item["ask_count"]),
                    "ok_count": int(item["ok_count"]),
                    "error_count": int(item["error_count"]),
                    "degraded_count": int(item["degraded_count"]),
                    "p50_ms": item.get("p50_ms"),
                    "p95_ms": item.get("p95_ms"),
                    "cache_hit_count": int(item["cache_hit_count"]),
                    "reliability": item.get("reliability") or {},
                    "sources": item.get("sources") or {},
                }
                for item in rows
            ],
            "ask_count": ask,
            "error_rate": round(errors / ask, 4) if ask else 0.0,
            "degraded_rate": round(degraded / ask, 4) if ask else 0.0,
            "cache_hit_rate": round(hits / ask, 4) if ask else 0.0,
            "p50_ms": float(p50) if p50 is not None else None,
            "p95_ms": float(p95) if p95 is not None else None,
        }

    def versions(self) -> dict[str, Any]:
        manifest = self._manifest() or {}
        version = int(self._store.schema_version())
        return {
            "app_version": self._app_version,
            "pipeline_version": self._pipeline_version,
            "kb_version": str(manifest.get("kb_version") or self._kb_version()),
            "manifest_version": int(manifest.get("manifest_version") or 0),
            "embedding_model": str(manifest.get("embedding_model") or ""),
            "collection": str(manifest.get("collection") or getattr(self._settings, "milvus_collection", "")),
            "chunk_size": int(manifest.get("chunk_size") or 0),
            "chunk_overlap": int(manifest.get("chunk_overlap") or 0),
            "ops_schema_version": version,
        }

    # ------------------------------------------------------------------ A5 聚合

    def aggregate_hours(self, *, since_hours: int = 2) -> int:
        """从错误流水 + 生产日志聚合小时桶（幂等 upsert）。

        真实 ask 明细由 A5 的结构化日志提供；此处只做「可运行的最小聚合」：
        以错误流水与指标表已有值为准，缺失时补零桶，保证页面不空转。
        """
        written = 0
        end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        for offset in range(since_hours):
            hour_start = end - timedelta(hours=offset)
            bucket = hour_start.isoformat(timespec="milliseconds").replace("+00:00", "Z")
            next_bucket = (hour_start + timedelta(hours=1)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            errors, _ = self._store.error_events(start=bucket, end=next_bucket, limit=2000)
            error_count = len(errors)
            self._store.upsert_metric_hour(
                {
                    "hour": bucket,
                    "ask_count": error_count,
                    "ok_count": 0,
                    "error_count": error_count,
                    "degraded_count": sum(1 for item in errors if item.get("degraded")),
                    "p50_ms": None,
                    "p95_ms": _p95([float(item["elapsed_ms"]) for item in errors if item.get("elapsed_ms")]),
                    "cache_hit_count": 0,
                    "reliability": {},
                    "sources": {},
                    "updated_at": now_iso(),
                }
            )
            written += 1
        return written

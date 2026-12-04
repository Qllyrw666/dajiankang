"""启动预热（P2）：把「第一次提问才付出」的冷启动开销提前到服务启动阶段。

实测（本机 CPU / Milvus Lite / 本机 Neo4j）：

==========================  ==========  ====================================
阶段                        首次耗时    说明
==========================  ==========  ====================================
缓存探测（无 Redis）        0.21s       顺带让熔断打开，后续请求不再空等
Neo4j 首次建连              ~0.02s     地址已是 IPv4 字面量（P0a）
BGE-M3 加载 + BM25 构建     ~15.5s      其中约 14s 是模型加载（2.1GB 权重）
==========================  ==========  ====================================

注意：预热**不增加常驻内存峰值**——这 2.1GB 权重在第一个开放式问题到达时
本来就要加载，预热只是把时间点从「首问」挪到「启动后」。真正的代价是：如果
部署从不走文献检索，预热会白占内存，因此**默认关闭**（``WARMUP_ON_STARTUP``）。

约束：
- 只做幂等的连接 / 加载 / 索引构建，**不发起 LLM 生成调用**（不烧 token）；
- 任一阶段失败只记录，不影响后续问答（12.1 降级链照常工作）；
- 与真实请求并发安全：``BgeM3Embeddings._load`` 有双检锁，不会加载两份模型；
- 分层：只依赖 ``application`` / ``domain``，不 import fastapi / infrastructure 实现。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from config.logging_config import get_logger

logger = get_logger(__name__)

__all__ = ["WarmupStep", "WarmupReport", "warm_service", "warm_in_background"]

# 预热探测文本：无副作用，只借它触发「模型加载 → Milvus 检索 → BM25 构建」
_WARMUP_QUERY = "预热"


@dataclass(frozen=True)
class WarmupStep:
    """单个预热阶段的结果；``ok=False`` 表示该依赖当前不可用（不影响问答）。"""

    name: str
    seconds: float
    ok: bool
    detail: str = ""


@dataclass
class WarmupReport:
    steps: list[WarmupStep] = field(default_factory=list)
    total_seconds: float = 0.0

    @property
    def ok(self) -> bool:
        return all(s.ok for s in self.steps)

    @property
    def failed(self) -> list[str]:
        return [s.name for s in self.steps if not s.ok]

    def summary(self) -> str:
        body = "，".join(
            f"{s.name}={s.seconds:.2f}s" + ("" if s.ok else "(不可用)") for s in self.steps
        )
        return f"预热完成 {self.total_seconds:.2f}s：{body}"


def _run_step(
    report: WarmupReport,
    name: str,
    fn: Callable[[], Any],
    on_step: Callable[[WarmupStep], None] | None,
) -> WarmupStep:
    started = time.perf_counter()
    ok = True
    detail = ""
    try:
        if fn() is False:
            ok = False
            detail = "依赖不可用"
    except Exception as exc:  # 预热失败绝不影响启动 / 问答
        ok = False
        # 保留异常文本与堆栈：预热失败是静默降级，只记类型几乎无法定位；
        # 脱敏由 RedactingFormatter 统一负责（含 traceback）。
        detail = f"{type(exc).__name__}: {str(exc)[:200]}"
        logger.warning("预热阶段 %s 失败", name, exc_info=True)
    step = WarmupStep(name=name, seconds=time.perf_counter() - started, ok=ok, detail=detail)
    report.steps.append(step)
    if on_step is not None:
        try:
            on_step(step)
        except Exception:  # 回调（打印进度）异常同样不得中断预热
            pass
    return step


def warm_service(
    service: Any,
    *,
    include_documents: bool = True,
    include_graph: bool = True,
    include_llm: bool = False,
    on_step: Callable[[WarmupStep], None] | None = None,
    document_retry_delay_seconds: float = 2.0,
    document_retry_attempts: int = 2,
) -> WarmupReport:
    """预热一个 ``QAService``（或任何暴露 ``dependencies`` 的等价对象）。幂等。"""
    report = WarmupReport()
    started = time.perf_counter()
    deps = getattr(service, "dependencies", None)
    if deps is None:
        logger.warning("预热跳过：对象未暴露 dependencies")
        report.total_seconds = time.perf_counter() - started
        return report

    # 1) 缓存：无 Redis 时顺便打开熔断，后续请求不再每次白等 connect_timeout
    _run_step(report, "cache", lambda: deps.cache.ping(), on_step)

    # 2) 图谱：建连（P0a 之后仅毫秒级，但能把首个图谱问答也变成热态）
    if include_graph:
        _run_step(report, "graph", lambda: deps.kg.ping(), on_step)

    # 3) 文献：BGE-M3 加载 → Milvus 打开 → BM25 构建（顺序由 search 内部保证）
    #
    # 重试一次是必须的：Milvus Lite 单进程独占，重启窗口内旧进程可能还没释放文件锁，
    # 首次 ping 会失败；失败会被留到首个文献请求，触发 42s 懒加载 → 30s 超时（实测 504）。
    if include_documents:
        attempts = max(1, int(document_retry_attempts))

        def _warm_documents() -> bool:
            for attempt in range(attempts):
                if attempt:
                    time.sleep(max(0.0, float(document_retry_delay_seconds)))
                try:
                    if not bool(deps.documents.ping()):
                        continue
                    deps.documents.search(_WARMUP_QUERY, top_k=1)
                    return True
                except Exception as exc:  # noqa: BLE001 - 失败留给下一次尝试
                    if attempt == attempts - 1:
                        raise
                    logger.warning(
                        "文献预热失败，%.0fs 后重试: %s",
                        float(document_retry_delay_seconds),
                        type(exc).__name__,
                    )
            return False

        _run_step(report, "documents", _warm_documents, on_step)

    # 4) LLM：默认不做（会消耗 token），需要真实探活时才开
    if include_llm:
        _run_step(report, "llm", lambda: deps.llm.ping(), on_step)

    report.total_seconds = time.perf_counter() - started
    logger.info(report.summary())
    return report


def warm_in_background(
    service_factory: Callable[[], Any],
    *,
    include_documents: bool = True,
    include_graph: bool = True,
    include_llm: bool = False,
    on_report: Callable[[WarmupReport], None] | None = None,
    name: str = "medical-qa-warmup",
) -> threading.Thread:
    """后台守护线程预热（服务启动不被十几秒的模型加载阻塞）。"""

    def _target() -> None:
        try:
            report = warm_service(
                service_factory(),
                include_documents=include_documents,
                include_graph=include_graph,
                include_llm=include_llm,
            )
            if on_report is not None:
                on_report(report)
        except Exception:
            logger.warning("后台预热异常结束", exc_info=True)

    thread = threading.Thread(target=_target, name=name, daemon=True)
    thread.start()
    return thread

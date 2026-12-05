"""S6 应用工厂：组装中间件、异常映射、依赖注入与路由。

``create_app()`` 是唯一入口，``main.py`` 只做一次调用。默认路径**不构造**
任何外部依赖（服务懒装配），因此存活探针 ``/health`` 与离线冒烟都不会触碰
Neo4j / Milvus / 模型 / LLM / Redis。

中间件顺序（Starlette 后添加的在外层）：
``RequestIdMiddleware`` → ``RateLimitMiddleware`` → 路由 / 异常映射。
request_id 先注入，保证限流 429、校验 400、异常 5xx 的统一错误体都能带上它。

分层：interfaces 是唯一允许 import fastapi 的业务分层；application / domain /
fallback 不 import 本层（有守护测试锁定方向）。
"""

from __future__ import annotations

import threading
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI

from config.logging_config import get_logger, setup_logging
from config.settings import Settings, load_settings

from contexts.medical_qa.interfaces.dependencies import (
    DEFAULT_RATE_LIMIT_MAX_REQUESTS,
    DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
    install_service,
)
from contexts.medical_qa.interfaces.errors import RequestIdMiddleware, register_exception_handlers
from contexts.medical_qa.interfaces.rate_limit import FixedWindowLimiter, RateLimitMiddleware
from contexts.medical_qa.interfaces.routes import router

logger = get_logger(__name__)

__all__ = ["create_app"]


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """启动/关闭钩子：可选的**后台**预热（默认关闭，见 ``WARMUP_ON_STARTUP``）。

    预热在守护线程里做（加载 BGE-M3 需要十几秒），不阻塞端口监听；
    关闭时释放问答服务登记的底层资源（Neo4j 驱动 / Redis 连接池 / Milvus 句柄），
    关闭路径幂等且异常静默——进程退出不应因为清理失败而报错。
    """
    if bool(getattr(app.state, "warmup_on_startup", False)):
        from contexts.medical_qa.interfaces.dependencies import ensure_service
        from contexts.medical_qa.warmup import warm_in_background

        logger.info("启动预热已开启：后台加载向量模型 / Milvus / BM25 索引")
        event = getattr(app.state, "warmup_event", None)

        def _on_report(report: Any) -> None:
            # 预热结果落 app.state，便于运维在进程内查看（不新增公开 API 契约）
            app.state.warmup_report = report
            if event is not None:
                event.set()

        # **先在 startup 内同步装配**，再交给后台线程预热。
        # 原因（实测）：首次 ``build_service`` 要 import pydantic / pymongo / pymilvus
        # 等约 5~6s，此前它由后台预热线程在 ``_BUILD_LOCK`` 内执行，首个请求会在这把锁上
        # 排队 5~6s（9.7s 首问里 5.7s 是纯等锁，分段耗时里看不到）。
        service = None
        try:
            service = ensure_service(app)
        except Exception:  # 装配失败保持懒装配语义：启动成功、请求时再试
            logger.warning("启动装配失败，保持懒装配（请求时再构建）", exc_info=True)
            if event is not None:
                event.set()
        if service is not None:
            warm_in_background(
                lambda: service,
                include_entity_names=True,
                include_llm_warm=True,
                on_report=_on_report,
            )
    yield
    service = getattr(app.state, "qa_service", None)
    close = getattr(service, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # 清理失败只记录，不再向上抛
            logger.warning("关闭问答服务资源失败", exc_info=True)


def create_app(
    settings: Settings | None = None,
    *,
    service: Any | None = None,
    overrides: dict[str, Any] | None = None,
    ask_timeout_seconds: float | None = None,
    rate_limit_max_requests: int | None = None,
    rate_limit_window_seconds: float | None = None,
    enable_rate_limit: bool = True,
    warmup_on_startup: bool | None = None,
) -> FastAPI:
    """构建 FastAPI 应用；测试可通过 ``service`` / ``overrides`` 注入替身。"""
    cfg = settings or load_settings()
    setup_logging(settings=cfg)

    app = FastAPI(
        title=cfg.app_name,
        version="0.2.0",
        docs_url="/docs" if cfg.app_debug else None,
        redoc_url=None,
        lifespan=_lifespan,
    )
    app.state.settings = cfg
    install_service(
        app,
        service=service,
        overrides=overrides,
        ask_timeout_seconds=ask_timeout_seconds,
    )
    warmup = cfg.warmup_on_startup if warmup_on_startup is None else bool(warmup_on_startup)
    # 测试环境绝不预热：否则会真的加载模型 / 连外部服务，破坏"零外部依赖"契约
    app.state.warmup_on_startup = bool(warmup) and cfg.app_env != "test"
    # P0-4 就绪门控：预热未完成时 /ask 最多等 warmup_wait_seconds。
    # 未开启预热的进程直接置位，请求路径零等待。
    app.state.warmup_event = threading.Event()
    app.state.warmup_wait_seconds = float(cfg.warmup_wait_seconds)
    if not app.state.warmup_on_startup:
        app.state.warmup_event.set()

    # 后 add 的在外层：RequestId 必须在限流之外，保证 429 错误体也有 request_id
    if enable_rate_limit:
        limiter = FixedWindowLimiter(
            max_requests=(
                DEFAULT_RATE_LIMIT_MAX_REQUESTS
                if rate_limit_max_requests is None else rate_limit_max_requests
            ),
            window_seconds=(
                DEFAULT_RATE_LIMIT_WINDOW_SECONDS
                if rate_limit_window_seconds is None else rate_limit_window_seconds
            ),
        )
        protected = frozenset({("POST", f"{cfg.api_prefix}/ask")})
        app.add_middleware(RateLimitMiddleware, limiter=limiter, protected=protected)
    app.add_middleware(RequestIdMiddleware)

    register_exception_handlers(app)
    app.include_router(router, prefix=cfg.api_prefix)

    @app.get("/health", tags=["system"], include_in_schema=False)
    async def liveness() -> dict:
        """轻量存活探针（S0 契约保持不变）：不查任何依赖、不回显配置。"""
        return {"status": "ok", "service": cfg.app_name, "env": cfg.app_env}

    return app

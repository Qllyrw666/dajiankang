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

from typing import Any

from fastapi import FastAPI

from config.logging_config import setup_logging
from config.settings import Settings, get_settings

from contexts.medical_qa.interfaces.dependencies import (
    DEFAULT_RATE_LIMIT_MAX_REQUESTS,
    DEFAULT_RATE_LIMIT_WINDOW_SECONDS,
    install_service,
)
from contexts.medical_qa.interfaces.errors import RequestIdMiddleware, register_exception_handlers
from contexts.medical_qa.interfaces.rate_limit import FixedWindowLimiter, RateLimitMiddleware
from contexts.medical_qa.interfaces.routes import router

__all__ = ["create_app"]


def create_app(
    settings: Settings | None = None,
    *,
    service: Any | None = None,
    overrides: dict[str, Any] | None = None,
    ask_timeout_seconds: float | None = None,
    rate_limit_max_requests: int | None = None,
    rate_limit_window_seconds: float | None = None,
    enable_rate_limit: bool = True,
) -> FastAPI:
    """构建 FastAPI 应用；测试可通过 ``service`` / ``overrides`` 注入替身。"""
    cfg = settings or get_settings()
    setup_logging(settings=cfg)

    app = FastAPI(
        title=cfg.app_name,
        version="0.2.0",
        docs_url="/docs" if cfg.app_debug else None,
        redoc_url=None,
    )
    app.state.settings = cfg
    install_service(
        app,
        service=service,
        overrides=overrides,
        ask_timeout_seconds=ask_timeout_seconds,
    )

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

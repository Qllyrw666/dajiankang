"""S6 接口层：依赖注入与运行时配置（组合根的接入点）。

设计约束：
- ``create_app`` 与 ``main`` 的 import 路径**不加载任何基础设施实现**：
  ``build_service`` 在首次真实问答 / 健康检查时才延迟导入并构造（懒装配），
  存活探针 ``/health`` 完全不触碰 Neo4j / Milvus / 模型 / LLM / Redis；
- 测试可通过 ``install_service(app, service=替身)`` 直接注入实现 ``ask`` /
  ``health`` 的对象，或通过 ``overrides`` 注入组合根的端口替身；
- 进程内单例（每个 worker 各一份），与 S5 组合根的用法一致；
- 不改 domain、不改任何端口签名。

分层：只依赖 ``fastapi.Request`` / 标准库；组合根在运行时延迟导入。
"""

from __future__ import annotations

import threading
from typing import Any

from fastapi import Request

__all__ = [
    "install_service",
    "ensure_service",
    "get_qa_service",
    "get_ask_timeout",
    "wait_warmup",
    "ASK_TIMEOUT_SECONDS",
    "DEFAULT_RATE_LIMIT_MAX_REQUESTS",
    "DEFAULT_RATE_LIMIT_WINDOW_SECONDS",
]

# 接口层保护参数（可由 create_app 参数覆盖，便于 E2E 注入小阈值）
ASK_TIMEOUT_SECONDS = 30.0
DEFAULT_RATE_LIMIT_MAX_REQUESTS = 60
DEFAULT_RATE_LIMIT_WINDOW_SECONDS = 60.0

_BUILD_LOCK = threading.Lock()


def install_service(
    app: Any,
    *,
    service: Any | None = None,
    overrides: dict[str, Any] | None = None,
    ask_timeout_seconds: float | None = None,
) -> None:
    """把问答服务（或替身）与运行时参数挂到 ``app.state``。"""
    app.state.qa_service = service
    app.state.qa_overrides = dict(overrides or {})
    app.state.ask_timeout_seconds = (
        ASK_TIMEOUT_SECONDS if ask_timeout_seconds is None else float(ask_timeout_seconds)
    )


def ensure_service(app: Any) -> Any:
    """取（或首次构造）问答服务单例；供路由与启动预热共用。"""
    service = app.state.qa_service
    if service is None:
        with _BUILD_LOCK:
            service = app.state.qa_service
            if service is None:
                # 延迟导入：避免 import main / create_app 时连带加载模型与驱动
                from contexts.medical_qa.composition import build_service

                overrides = app.state.qa_overrides or None
                # N-1：必须透传应用级 settings，否则 create_app(settings=...) 的自定义配置
                # （自定义 Neo4j 地址 / 超时 / 前缀）在懒装配时会被 get_settings() 覆盖
                service = build_service(
                    settings=getattr(app.state, "settings", None),
                    overrides=overrides,
                )
                # P0-4：把"预热是否结束"以回调注入依赖，应用层不感知 fastapi / app.state。
                # 预热未结束时检索节点跳过文献，避免首问与 BGE-M3 冷加载抢权重。
                deps = getattr(service, "dependencies", None)
                if deps is not None and hasattr(deps, "warmup_done"):

                    def _warmup_done() -> bool:
                        event = getattr(app.state, "warmup_event", None)
                        return True if event is None else bool(event.is_set())

                    try:
                        deps.warmup_done = _warmup_done
                    except Exception:  # noqa: BLE001 - 注入失败按"已就绪"处理
                        pass
                app.state.qa_service = service
    return service


def get_qa_service(request: Request) -> Any:
    """取问答服务；未注入时首次调用才延迟构造真实服务（组合根）。"""
    return ensure_service(request.app)


def get_ask_timeout(request: Request) -> float:
    return float(getattr(request.app.state, "ask_timeout_seconds", ASK_TIMEOUT_SECONDS))


def wait_warmup(request: Request) -> None:
    """P0-4 就绪门控：预热未完成时最多等 ``warmup_wait_seconds``（默认 3s）。

    - 未开启预热（测试 / 常规部署）：``warmup_event`` 已置位，零等待；
    - 预热失败：``warm_in_background`` 保证回调一次并置位，不会让每个请求都白等；
    - 预热仍在跑：等到完成或超时（超时按"未就绪"继续回答，依赖故障照常降级）。
    """
    event = getattr(request.app.state, "warmup_event", None)
    if event is None:
        return
    try:
        timeout = float(getattr(request.app.state, "warmup_wait_seconds", 0.0) or 0.0)
    except (TypeError, ValueError):
        timeout = 0.0
    try:
        event.wait(timeout if timeout > 0 else 0.0)
    except Exception:  # noqa: BLE001 - 门控失败绝不阻断问答
        pass

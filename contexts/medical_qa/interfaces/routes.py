"""S6 接口层路由：``POST {prefix}/ask`` 与 ``GET {prefix}/health``。

HTTP 语义（用户裁决 S6 边界 1：语义化 HTTP 码 + 统一错误体业务码）：

===============================  =====  ==========================================
场景                             HTTP   响应体
===============================  =====  ==========================================
业务结果 ok/依据不足/无结果/降级  200    AskResponse（回答内容 + 回答状态 + 提示）
非法查询被拒（rejected）          400    ErrorResponse(QUERY_REJECTED)
服务整体不可用                    503    ErrorResponse(SERVICE_UNAVAILABLE) 通用体
请求校验失败（空/超长/类型等）    400    ErrorResponse(INVALID_REQUEST)
限流                              429    ErrorResponse(RATE_LIMITED)
处理超时                          504    ErrorResponse(GATEWAY_TIMEOUT)
依赖异常冒泡 / 未捕获异常          503/500 对应统一错误体（通用文案，不泄露细节）
===============================  =====  ==========================================

说明：S5 降级链会把单点依赖故障收敛为 FALLBACK 模板回答（NFR-AVA-01），
这类**有回答内容**的结果仍返回 200 + AskResponse，以完整保留 14.13.2 的
「回答内容 / 回答状态 / 提示」；只有「拒绝」与「整体不可用」这类没有有效
回答的业务状态，才按语义化裁决映射为 4xx / 5xx 统一错误体。

分层：只依赖 interfaces / domain / config，不 import infrastructure 适配器。
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request

from config.logging_config import get_logger

from contexts.medical_qa.application.health_probe import run_with_timeout
from contexts.medical_qa.domain.enums import AnswerStatus
from contexts.medical_qa.infrastructure.errors import InfrastructureError
from contexts.medical_qa.interfaces.dependencies import get_ask_timeout, get_qa_service
from contexts.medical_qa.interfaces.errors import ApiError, get_request_id
from contexts.medical_qa.interfaces.schemas import (
    AskRequest,
    AskResponse,
    ErrorCode,
    HealthResponse,
)

logger = get_logger(__name__)

__all__ = ["router"]

router = APIRouter()


@router.post("/ask", response_model=AskResponse, tags=["medical_qa"])
async def ask(payload: AskRequest, request: Request) -> AskResponse:
    """14.13：问题 → 回答 + 回答状态 + 提示（+ 依据摘要 + request_id）。"""
    service = get_qa_service(request)
    try:
        answer = await asyncio.wait_for(
            asyncio.to_thread(service.ask, payload.question),
            timeout=get_ask_timeout(request),
        )
    except TimeoutError:
        logger.warning("问答处理超时")
        raise ApiError(ErrorCode.GATEWAY_TIMEOUT) from None
    except InfrastructureError:
        # 交给全局异常映射 → 503 SERVICE_UNAVAILABLE（通用文案）
        raise
    except Exception:
        # 交给全局异常映射 → 500 INTERNAL_ERROR（只记类型，不回显）
        raise

    if answer.status is AnswerStatus.REJECTED:
        raise ApiError(ErrorCode.QUERY_REJECTED)
    if answer.status is AnswerStatus.SERVICE_UNAVAILABLE:
        raise ApiError(ErrorCode.SERVICE_UNAVAILABLE)
    return AskResponse.from_answer(answer, get_request_id(request))


@router.get("/health", response_model=HealthResponse, tags=["system"])
async def health(request: Request) -> HealthResponse:
    """FR-030 / 14.14：反映各依赖状态。

    进程存活即返回 200；``status`` 由依赖明细推导（ok / degraded / unavailable）。
    依赖明细是设计内的可观测字段，不属于「内部错误」，因此本接口不产生 5xx，
    严格满足「500/503 只返回通用 message + request_id」的裁决。
    """
    cfg = request.app.state.settings
    service = get_qa_service(request)
    # D-R1 外层兜底：wait_for 取消不了正在运行的线程（to_thread 的 future 无法真正
    # 取消），因此用 daemon 线程 + 超时等待实现「到点就返回」；内层 probe_all 本身
    # 已有每依赖 2s 预算，这里是实现异常时的最后一道保险。
    raw = await asyncio.to_thread(
        run_with_timeout, service.health, cfg.health_total_timeout_seconds
    )
    if raw is None:
        logger.warning("健康检查超时，按依赖不可用返回")
        raw = {"knowledge_graph": False, "documents": False, "llm": False, "cache": False}
    flags = {str(k): bool(v) for k, v in dict(raw).items()}

    if flags and all(flags.values()):
        status = "ok"
    elif any(flags.values()):
        status = "degraded"
    else:
        status = "unavailable"

    return HealthResponse(
        status=status,
        service=cfg.app_name,
        env=cfg.app_env,
        dependencies=flags,
        request_id=get_request_id(request),
    )

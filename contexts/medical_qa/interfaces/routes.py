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
import inspect
import uuid
from urllib.parse import quote

from fastapi import APIRouter, Request, Response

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
    SessionResponse,
)

logger = get_logger(__name__)

__all__ = ["router"]

router = APIRouter()


def _memory_of(service) -> object | None:
    """取出已装配的会话记忆端口（未启用 / 替身服务时为 None）。"""
    deps = getattr(service, "dependencies", None)
    return getattr(deps, "memory", None)


def _ask_service(service, question: str, session_id: str | None):
    """调用问答服务，并按签名能力取回会话调试信息。

    入口始终是 ``service.ask``（唯一公共方法）：这样测试里替换 ``ask`` 的替身
    （例如「抛异常 → 500」）依然生效；只有真实 ``QAService`` 才支持 ``trace``/
    ``session_id`` 参数，老替身按单轮调用（向后兼容）。
    """
    trace: dict = {}
    ask = service.ask
    try:
        params = inspect.signature(ask).parameters
    except (TypeError, ValueError):  # pragma: no cover - 可调用对象无签名
        params = {}
    if "trace" in params:
        return ask(question, session_id, trace=trace), trace
    if "session_id" in params:
        return ask(question, session_id), trace
    return ask(question), trace


@router.post("/ask", response_model=AskResponse, tags=["medical_qa"])
async def ask(payload: AskRequest, request: Request, response: Response) -> AskResponse:
    """14.13：问题 → 回答 + 回答状态 + 提示（+ 依据摘要 + request_id）。

    P0 会话：可选 ``session_id``（不传 = 单轮）；会话信息只走响应头，
    **响应体字段集不变**（仍由 ``AskResponse`` 的 9 个字段严格约束）。
    """
    try:
        # N-3：懒装配失败（配置/依赖不可用）也必须在 try 内，否则会落到 500
        service = get_qa_service(request)
        answer, trace = await asyncio.wait_for(
            asyncio.to_thread(_ask_service, service, payload.question, payload.session_id),
            timeout=get_ask_timeout(request),
        )
    except TimeoutError:
        logger.warning("问答处理超时")
        raise ApiError(ErrorCode.GATEWAY_TIMEOUT) from None
    except InfrastructureError:
        # 交给全局异常映射 → 503 SERVICE_UNAVAILABLE（通用文案）
        logger.warning("问答服务不可用", exc_info=True)
        raise
    except Exception:
        # 交给全局异常映射 → 500 INTERNAL_ERROR（只记类型，不回显）
        raise

    if answer.status is AnswerStatus.REJECTED:
        raise ApiError(ErrorCode.QUERY_REJECTED)
    if answer.status is AnswerStatus.SERVICE_UNAVAILABLE:
        raise ApiError(ErrorCode.SERVICE_UNAVAILABLE)

    # A-3：只有「记忆端口已装配」时 trace 才带回 session_id；未启用时一律不回显。
    session_id = trace.get("session_id")
    if session_id:
        response.headers["X-Session-Id"] = str(session_id)
        cfg = request.app.state.settings
        # B5：中文值必须 percent-encode，否则 latin-1 编码响应头会 500
        if cfg.memory_expose_rewrite and trace.get("rewrite_applied"):
            resolved = str(trace.get("standalone_question") or "")
            if resolved:
                response.headers["X-Resolved-Question"] = quote(resolved, safe="")
    return AskResponse.from_answer(answer, get_request_id(request))


@router.post("/sessions", response_model=SessionResponse, tags=["medical_qa"])
async def create_session(request: Request) -> SessionResponse:
    """新建会话（D6）：返回服务端生成的不可预测 id，供客户端后续复用。"""
    service = get_qa_service(request)
    if _memory_of(service) is None:
        raise ApiError(ErrorCode.NOT_FOUND)
    return SessionResponse(session_id=uuid.uuid4().hex)


@router.delete("/sessions/{session_id}", status_code=204, tags=["medical_qa"])
async def delete_session(session_id: str, request: Request) -> Response:
    """一键清除会话（FR-041 隐私口径）；幂等：不存在的会话同样返回 204。"""
    service = get_qa_service(request)
    memory = _memory_of(service)
    if memory is None:
        raise ApiError(ErrorCode.NOT_FOUND)
    try:
        await asyncio.to_thread(memory.clear, session_id)
    except Exception:  # noqa: BLE001 - 清除失败不应 5xx 暴露内部细节
        logger.warning("会话清除失败（忽略）", exc_info=False)
    return Response(status_code=204)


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
    try:
        raw = await asyncio.to_thread(
            run_with_timeout, service.health, cfg.health_total_timeout_seconds
        )
    except Exception:
        # L-1：本接口承诺「进程存活即 200」，探测自身异常也必须降级为依赖不可用
        logger.warning("健康检查执行失败，按依赖不可用返回", exc_info=True)
        raw = None
    if raw is None:
        logger.warning("健康检查超时或失败，按依赖不可用返回")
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

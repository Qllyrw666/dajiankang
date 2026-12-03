"""DeepSeek（OpenAI 兼容协议）LLM 适配器（S2-4）。

实现 ``domain.ports.LlmPort``：
- ``ChatOpenAI`` 的 base_url / api_key / model / timeout / temperature / max_tokens
  全部来自 ``config.Settings``，密钥以 ``SecretStr`` 传入，不进入代码与日志；
- ``max_retries=0``：本次 S2 只发起一次真实调用，不因重试放大次数与费用；
- 任何失败包装为 InfrastructureError 子类（12.3 / FR-027），供 S5 降级链使用；
- ``ping()`` 发一条极短消息做连通性检查，异常时返回 False 而非抛出（12.1）。
"""

from __future__ import annotations

import time
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI

from config.logging_config import get_logger
from config.settings import Settings, get_settings

from .errors import ConfigurationError, InfrastructureError, ServiceUnavailableError

logger = get_logger(__name__)

_PING_SYSTEM = "You are a concise assistant."
_PING_USER = "请只回复：OK"


class OpenAILlmAdapter:
    """LlmPort 的 OpenAI 兼容实现；构造不发起任何网络请求。"""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self._client: Any | None = None
        # 健康检查专用客户端：独立短超时，不污染主生成链路的 timeout
        self._ping_client: Any | None = None

    def __repr__(self) -> str:
        # 只暴露非敏感信息；不含 api_key / SecretStr / 内部对象
        return (
            f"OpenAILlmAdapter(model={self._settings.llm_model!r}, "
            f"base_url={self._settings.llm_api_base!r})"
        )

    def _build_client(self) -> Any:
        if self._client is not None:
            return self._client
        api_key = self._settings.llm_api_key.get_secret_value()
        if not api_key:
            raise ConfigurationError("大模型服务未配置，服务暂时不可用。")
        try:
            # 使用 langchain-openai 1.x 的规范参数名：base_url / api_key / timeout。
            # 旧名 openai_api_base / openai_api_key / request_timeout 只是字段别名，
            # 属遗留写法，后续大版本会移除。
            self._client = ChatOpenAI(
                model=self._settings.llm_model,
                base_url=self._settings.llm_api_base,
                api_key=self._settings.llm_api_key,
                temperature=self._settings.llm_temperature,
                # 规范名是 max_completion_tokens（max_tokens 只是字段别名）；
                # ChatOpenAI 1.x 会把它映射为 OpenAI 兼容协议的 max_tokens。
                max_completion_tokens=self._settings.llm_max_tokens,
                timeout=self._settings.llm_timeout_seconds,
                max_retries=0,
            )
        except Exception as exc:
            logger.warning("ChatOpenAI 构造失败: %s", type(exc).__name__)
            raise ServiceUnavailableError() from None
        return self._client

    def _build_ping_client(self) -> Any:
        """健康检查专用客户端：短超时（默认 3s），让探测线程快速结束。"""
        if self._ping_client is not None:
            return self._ping_client
        api_key = self._settings.llm_api_key.get_secret_value()
        if not api_key:
            raise ConfigurationError("大模型服务未配置，服务暂时不可用。")
        try:
            self._ping_client = ChatOpenAI(
                model=self._settings.llm_model,
                base_url=self._settings.llm_api_base,
                api_key=self._settings.llm_api_key,
                temperature=0.0,
                max_completion_tokens=self._settings.llm_max_tokens,
                timeout=self._settings.health_llm_ping_timeout_seconds,
                max_retries=0,
            )
        except Exception as exc:
            logger.warning("ChatOpenAI(ping) 构造失败: %s", type(exc).__name__)
            raise ServiceUnavailableError() from None
        return self._ping_client

    def chat(self, system: str, user: str) -> str:
        """发送 system + user 消息，返回非空文本；失败统一包装。"""
        try:
            client = self._build_client()
            response = client.invoke(
                [
                    SystemMessage(content=str(system)),
                    HumanMessage(content=str(user)),
                ]
            )
            content = getattr(response, "content", response)
            if isinstance(content, list):
                content = "".join(str(part) for part in content)
            text = str(content).strip()
            if not text:
                raise ServiceUnavailableError()
            return text
        except InfrastructureError:
            raise
        except Exception as exc:
            # 只记录异常类型，绝不把原始异常（可能含 URL / 请求头 / 密钥）写入日志
            logger.warning("LLM 调用失败: %s", type(exc).__name__)
            raise ServiceUnavailableError() from None

    def ping(self) -> bool:
        """连通性检查；一条极短消息 + 专用短超时，任何异常返回 False。"""
        try:
            response = self._build_ping_client().invoke(
                [
                    SystemMessage(content=str(_PING_SYSTEM)),
                    HumanMessage(content=str(_PING_USER)),
                ]
            )
            content = getattr(response, "content", response)
            if isinstance(content, list):
                content = "".join(str(part) for part in content)
            return bool(str(content).strip())
        except Exception as exc:
            logger.warning("LLM ping 失败: %s", type(exc).__name__)
            return False

    def timed_ping(self) -> tuple[bool, float]:
        """返回 (是否可用, 耗时秒)，供 S2 报告记录，不额外发起调用。"""
        started = time.perf_counter()
        ok = self.ping()
        return ok, time.perf_counter() - started


__all__ = ["OpenAILlmAdapter", "_PING_SYSTEM", "_PING_USER"]

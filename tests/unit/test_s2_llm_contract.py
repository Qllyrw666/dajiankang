"""S2-4 单元测试：DeepSeek LLM 适配器契约（纯 Mock，不联网）。"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from config.settings import Settings, get_settings
from contexts.medical_qa.domain.ports import LlmPort
from contexts.medical_qa.infrastructure import llm as llm_module
from contexts.medical_qa.infrastructure.errors import (
    ConfigurationError,
    ServiceUnavailableError,
)
from contexts.medical_qa.infrastructure.llm import (
    _PING_SYSTEM,
    _PING_USER,
    OpenAILlmAdapter,
)

pytestmark = pytest.mark.unit


class FakeChatOpenAI:
    created: list[dict] = []
    fail: Exception | None = None
    last_messages: list | None = None

    def __init__(self, **kwargs):
        FakeChatOpenAI.created.append(kwargs)

    def invoke(self, messages):
        FakeChatOpenAI.last_messages = messages
        if FakeChatOpenAI.fail is not None:
            raise FakeChatOpenAI.fail
        return SimpleNamespace(content="  这是一条模拟回答  ")


@pytest.fixture(autouse=True)
def fake_openai(monkeypatch):
    FakeChatOpenAI.created = []
    FakeChatOpenAI.fail = None
    FakeChatOpenAI.last_messages = None
    monkeypatch.setattr(llm_module, "ChatOpenAI", FakeChatOpenAI)
    yield


def test_implements_llm_port():
    assert isinstance(OpenAILlmAdapter(), LlmPort)


def test_constructor_args_come_from_settings():
    settings = get_settings()
    adapter = OpenAILlmAdapter(settings)
    adapter.chat("sys", "user")
    assert len(FakeChatOpenAI.created) == 1
    kwargs = FakeChatOpenAI.created[0]
    # deepseek-chat 即将弃用，基线统一为 deepseek-flash（settings 默认值与 .env.example
    # 同值），因此这里显式锁定型号，防止回退到旧模型
    assert kwargs["model"] == settings.llm_model == "deepseek-flash"
    # langchain-openai 1.x 规范参数名（旧名 openai_api_base/openai_api_key/request_timeout
    # 只是字段别名，属遗留写法）
    assert kwargs["base_url"] == settings.llm_api_base
    assert isinstance(kwargs["api_key"], SecretStr)
    assert kwargs["api_key"].get_secret_value() == settings.llm_api_key.get_secret_value()
    assert kwargs["temperature"] == settings.llm_temperature
    # 规范名是 max_completion_tokens（ChatOpenAI 1.x 的字段别名，内部仍映射为
    # OpenAI 兼容协议的 max_tokens）
    assert kwargs["max_completion_tokens"] == settings.llm_max_tokens
    assert kwargs["timeout"] == settings.llm_timeout_seconds
    assert kwargs["max_retries"] == 0, "禁止重试，避免放大调用次数"


def test_chat_returns_trimmed_text_and_builds_messages():
    assert OpenAILlmAdapter().chat("你是助手", "高血压宜吃什么") == "这是一条模拟回答"
    messages = FakeChatOpenAI.last_messages
    assert messages is not None
    assert len(messages) == 2
    assert messages[0].content == "你是助手"
    assert messages[1].content == "高血压宜吃什么"


def test_chat_failure_wrapped_without_secrets(caplog):
    settings = get_settings()
    secret = settings.llm_api_key.get_secret_value()
    FakeChatOpenAI.fail = RuntimeError(f"connection failed with key={secret} /secret/path")
    with caplog.at_level(logging.WARNING):
        with pytest.raises(ServiceUnavailableError) as excinfo:
            OpenAILlmAdapter().chat("s", "u")
    assert secret not in str(excinfo.value)
    assert "/secret/" not in str(excinfo.value)
    assert "Traceback" not in str(excinfo.value)
    assert secret not in caplog.text
    assert excinfo.value.code == "SERVICE_UNAVAILABLE"


def test_repr_and_str_hide_api_key():
    settings = get_settings()
    secret = settings.llm_api_key.get_secret_value()
    adapter = OpenAILlmAdapter(settings)
    assert secret not in repr(adapter)
    assert secret not in str(adapter)
    assert settings.llm_model in repr(adapter)


def test_ping_true_and_false():
    assert OpenAILlmAdapter().ping() is True
    messages = FakeChatOpenAI.last_messages
    assert messages is not None
    assert messages[1].content == _PING_USER
    assert messages[0].content == _PING_SYSTEM

    FakeChatOpenAI.fail = RuntimeError("offline")
    assert OpenAILlmAdapter().ping() is False


def test_timed_ping_records_elapsed_without_extra_call():
    ok, elapsed = OpenAILlmAdapter().timed_ping()
    assert ok is True
    assert elapsed >= 0.0
    assert len(FakeChatOpenAI.created) == 1


def test_missing_api_key_is_configuration_error_and_ping_false():
    settings = Settings(llm_api_key=SecretStr(""))
    adapter = OpenAILlmAdapter(settings)
    with pytest.raises(ConfigurationError):
        adapter.chat("s", "u")
    assert adapter.ping() is False
    assert FakeChatOpenAI.created == []

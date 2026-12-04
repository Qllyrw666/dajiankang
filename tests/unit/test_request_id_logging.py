"""request_id 进日志（P1-d）。

页面上的「复制 request_id」必须真的能拿去 grep 日志，否则这个按钮是半残的。
本文件锁定两件事：

1. ``RequestIdLogFilter`` 会把 contextvar 里的 rid 注入每条日志记录，
   无请求上下文（启动 / 预热线程）时写 ``-``；
2. 同一次 ``/ask`` 的响应体 rid 与「问答完成」日志行上的 rid 完全一致。
"""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from config.logging_config import (
    RequestIdLogFilter,
    reset_request_id,
    set_request_id,
)
from config.settings import get_settings
from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.interfaces.app import create_app

pytestmark = pytest.mark.unit

_PREFIX = get_settings().api_prefix


class _StubService:
    def ask(self, question: str) -> Answer:
        return Answer.success("替身回答。")

    def health(self) -> dict[str, bool]:
        return {"knowledge_graph": True}


def _make_record(message: str = "hello") -> logging.LogRecord:
    return logging.LogRecord(
        name="tests", level=logging.INFO, pathname=__file__, lineno=1,
        msg=message, args=(), exc_info=None,
    )


def test_filter_defaults_to_dash_without_request():
    record = _make_record()
    RequestIdLogFilter().filter(record)
    assert record.request_id == "-"


def test_filter_reads_contextvar():
    token = set_request_id("rid-context-0001")
    try:
        record = _make_record()
        RequestIdLogFilter().filter(record)
        assert record.request_id == "rid-context-0001"
    finally:
        reset_request_id(token)


class _ListHandler(logging.Handler):
    """自建 handler：不依赖 pytest logging 插件的捕获配置。"""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def test_ask_log_carries_same_request_id_as_response():
    handler = _ListHandler()
    root = logging.getLogger()
    root.addHandler(handler)
    rid = "rid-ask-0001"

    try:
        app = create_app(service=_StubService(), enable_rate_limit=False)
        # create_app → setup_logging 会把 root 级别重置为配置值（本机 .env 可能是 WARNING）
        root.setLevel(logging.INFO)
        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.post(
                f"{_PREFIX}/ask",
                json={"question": "难产有哪些症状"},
                headers={"X-Request-ID": rid},
            )
    finally:
        root.removeHandler(handler)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["request_id"] == rid

    completed = [
        record for record in handler.records if record.getMessage().startswith("问答完成")
    ]
    assert completed, "缺少「问答完成」日志行"
    # setup_logging 会给我自建的 handler 也挂上同名过滤器
    assert all(record.request_id == rid for record in completed)
    # 日志里只放状态与耗时，不放问题原文（避免用户提问进日志）
    assert "难产" not in completed[-1].getMessage()


class _BoomService:
    """/ask 内抛未预期异常，验证 5xx 路径的日志同样带 rid。"""

    def ask(self, question: str):
        raise RuntimeError("boom")

    def health(self) -> dict[str, bool]:
        return {"knowledge_graph": True}


def test_exception_log_carries_request_id():
    handler = _ListHandler()
    root = logging.getLogger()
    root.addHandler(handler)
    rid = "rid-boom-0001"

    try:
        app = create_app(service=_BoomService(), enable_rate_limit=False)
        root.setLevel(logging.INFO)
        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.post(
                f"{_PREFIX}/ask",
                json={"question": "难产有哪些症状"},
                headers={"X-Request-ID": rid},
            )
    finally:
        root.removeHandler(handler)

    assert response.status_code == 500, response.text
    # 响应头 / 响应体 / 日志三处的 rid 必须一致，否则"复制 request_id 去 grep"就是空的
    assert response.headers["X-Request-ID"] == rid
    assert response.json()["request_id"] == rid

    error_records = [r for r in handler.records if r.levelno >= logging.ERROR]
    assert error_records, "5xx 路径没有记录错误日志"
    assert all(r.request_id == rid for r in error_records)
    assert "boom" not in " ".join(r.getMessage() for r in error_records)


def test_request_id_propagates_into_thread_pool():
    """``asyncio.to_thread`` 会复制当前上下文，线程池里的日志必须仍是同一个 rid。"""
    import asyncio

    rid = "rid-thread-0001"

    def _log_from_thread() -> str:
        record = _make_record()
        RequestIdLogFilter().filter(record)
        return record.request_id

    token = set_request_id(rid)
    try:
        assert asyncio.run(asyncio.to_thread(_log_from_thread)) == rid
    finally:
        reset_request_id(token)

    # 退出请求上下文后必须复位，避免串到下一个请求
    record = _make_record()
    RequestIdLogFilter().filter(record)
    assert record.request_id == "-"

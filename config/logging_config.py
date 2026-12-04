"""日志初始化与密钥脱敏（S0）。

FR-027 / NFR-USE-04 / ACC-030/031：内部错误、堆栈、密钥不得出现在给用户的响应中；
日志同样必须脱敏，避免密钥随日志文件泄露。

脱敏分两层（评审 M-2）：

1. :class:`RedactingFormatter` —— 在**最终文本**上脱敏，覆盖 ``message``、
   异常堆栈（``exc_text``）与 ``stack_info``。旧实现只处理 ``record.msg``，
   第三方库以 ``exc_info=True`` 记录的异常文本会原样落盘。
2. :class:`SecretRedactingFilter` —— 兼容既有用法，对 ``record.getMessage()`` 脱敏。

密钥集合是模块级共享注册表：``setup_logging`` 每次调用都会把当前配置并入，
``add_secrets`` 可在运行期补充，所有 formatter / filter 立即生效（旧实现只在
第一次调用时快照，之后新增密钥永不生效）。
"""

from __future__ import annotations

import contextvars
import logging
from typing import Iterable

from .settings import Settings, get_settings

#: 请求级 request_id 上下文（接口层中间件写入，日志过滤器读取）。
#: 用 contextvar 而不是全局变量：asyncio.to_thread 会复制当前上下文，
#: 因此线程池里产生的日志也能带上同一个 rid。
_REQUEST_ID: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")


def set_request_id(request_id: str) -> contextvars.Token:
    return _REQUEST_ID.set(request_id or "-")


def reset_request_id(token: contextvars.Token) -> None:
    try:
        _REQUEST_ID.reset(token)
    except ValueError:  # pragma: no cover - token 已失效时保持静默
        pass


def current_request_id() -> str:
    return _REQUEST_ID.get()

_REDACTED = "***REDACTED***"
_MIN_SECRET_LEN = 6

# 进程级密钥注册表（只增不减：宁可多脱敏，不可漏脱敏）
_SECRETS: list[str] = []


def redact(text: str, secrets: Iterable[str]) -> str:
    """把明文密钥替换为占位符。"""
    for secret in secrets:
        if secret and len(secret) >= _MIN_SECRET_LEN:
            text = text.replace(secret, _REDACTED)
    return text


def add_secrets(secrets: Iterable[str]) -> None:
    """运行期补充密钥（幂等）。供 ``create_app`` 与配置热更新调用。"""
    for secret in secrets:
        if secret and len(secret) >= _MIN_SECRET_LEN and secret not in _SECRETS:
            _SECRETS.append(secret)


def current_secrets() -> tuple[str, ...]:
    """当前已登记的密钥（只读快照，供测试与诊断使用）。"""
    return tuple(_SECRETS)


class RedactingFormatter(logging.Formatter):
    """在格式化结果上脱敏：这是唯一能覆盖 traceback 的位置。"""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record), _SECRETS)


class RequestIdLogFilter(logging.Filter):
    """给每条日志补 ``request_id`` 字段，便于用页面复制的 id 直接 grep。

    中间件之外（启动、后台预热线程）没有请求上下文，统一记为 ``-``。
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if not getattr(record, "request_id", None):
            record.request_id = _REQUEST_ID.get()
        return True


class SecretRedactingFilter(logging.Filter):
    """挂载在 handler 上，对 ``record.msg % args`` 做脱敏（兼容层）。"""

    def __init__(self, secrets: Iterable[str] | None = None) -> None:
        super().__init__()
        self._secrets = [s for s in (secrets or ()) if s and len(s) >= _MIN_SECRET_LEN]

    def add_secrets(self, secrets: Iterable[str]) -> None:
        for s in secrets:
            if s and len(s) >= _MIN_SECRET_LEN and s not in self._secrets:
                self._secrets.append(s)

    def _effective(self) -> list[str]:
        merged = list(self._secrets)
        merged.extend(s for s in _SECRETS if s not in merged)
        return merged

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        cleaned = redact(message, self._effective())
        if cleaned != message:
            record.msg = cleaned
            record.args = ()
        return True


# uvicorn / fastapi 自建 handler 默认 propagate=False，会绕过 root 的脱敏链路
_THIRD_PARTY_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access", "fastapi")


def _route_third_party_to_root(fmt: logging.Formatter) -> None:
    """让第三方 logger 走 root handler，从而复用同一套脱敏 formatter。"""
    for name in _THIRD_PARTY_LOGGERS:
        log = logging.getLogger(name)
        if log.handlers:
            log.handlers.clear()
        log.propagate = True
        for handler in log.handlers:  # pragma: no cover - 清空后不会进入
            handler.setFormatter(fmt)


def setup_logging(level: str | None = None, settings: Settings | None = None) -> None:
    """配置 root logger；重复调用不会重复添加 handler，且每次刷新密钥集合。"""
    cfg = settings or get_settings()
    root = logging.getLogger()
    root.setLevel(getattr(logging, (level or cfg.log_level).upper(), logging.INFO))

    add_secrets(cfg.secret_values)

    fmt = RedactingFormatter(
        "%(asctime)s | %(levelname)-7s | rid=%(request_id)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    if not root.handlers:
        root.addHandler(logging.StreamHandler())
    for handler in root.handlers:
        handler.setFormatter(fmt)
        if not any(isinstance(f, SecretRedactingFilter) for f in handler.filters):
            handler.addFilter(SecretRedactingFilter(_SECRETS))
        if not any(isinstance(f, RequestIdLogFilter) for f in handler.filters):
            handler.addFilter(RequestIdLogFilter())

    _route_third_party_to_root(fmt)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)

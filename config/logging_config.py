"""日志初始化与密钥脱敏（S0）。

FR-027 / NFR-USE-04 / ACC-030/031：内部错误、堆栈、密钥不得出现在给用户的响应中；
日志同样必须脱敏，避免密钥随日志文件泄露。
"""

from __future__ import annotations

import logging
from typing import Iterable

from .settings import Settings, get_settings

_REDACTED = "***REDACTED***"


def redact(text: str, secrets: Iterable[str]) -> str:
    """把明文密钥替换为占位符。"""
    for secret in secrets:
        if secret and len(secret) >= 6:
            text = text.replace(secret, _REDACTED)
    return text


class SecretRedactingFilter(logging.Filter):
    """挂载在 handler 上，对最终日志消息做脱敏。"""

    def __init__(self, secrets: Iterable[str]) -> None:
        super().__init__()
        self._secrets = [s for s in secrets if s and len(s) >= 6]

    def add_secrets(self, secrets: Iterable[str]) -> None:
        for s in secrets:
            if s and len(s) >= 6 and s not in self._secrets:
                self._secrets.append(s)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        cleaned = redact(message, self._secrets)
        if cleaned != message:
            record.msg = cleaned
            record.args = ()
        return True


def setup_logging(level: str | None = None, settings: Settings | None = None) -> None:
    """配置 root logger；重复调用不会重复添加 handler。"""
    cfg = settings or get_settings()
    root = logging.getLogger()
    root.setLevel(getattr(logging, (level or cfg.log_level).upper(), logging.INFO))

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    filter_ = SecretRedactingFilter(cfg.secret_values)

    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(fmt)
        root.addHandler(handler)
    for handler in root.handlers:
        handler.setFormatter(fmt)
        if not any(isinstance(f, SecretRedactingFilter) for f in handler.filters):
            handler.addFilter(filter_)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)

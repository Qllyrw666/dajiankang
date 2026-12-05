"""ops_console 时间源：全库唯一的时间戳出口。

冻结约束（D3-5）：运维库所有时间列统一由 :func:`now_iso` 产出，
格式为 **UTC ISO8601 毫秒 + ``Z``**（例：``2026-12-05T14:10:25.123Z``）；
**禁止**在 ops_console 任何模块里裸用 ``datetime.now()``（无时区）或
``datetime.utcnow()``（已废弃且无时区语义）——由
``tests/unit/test_ops_schema_contract.py`` 扫描守护。

放在 domain：application 与 infrastructure 都能依赖它，且不引入任何框架。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

__all__ = ["ISO_MS_Z_PATTERN", "now_iso", "now_utc", "parse_iso", "shift", "to_iso"]

#: 时间格式（用于契约测试与文档）：YYYY-MM-DDTHH:MM:SS.sssZ
ISO_MS_Z_PATTERN = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$"


def now_utc() -> datetime:
    """当前 UTC 时间（带时区）；应用层做时间运算用它，存库用 :func:`to_iso`。"""
    return datetime.now(timezone.utc)


def to_iso(value: datetime) -> str:
    """datetime → 存库字符串（UTC ISO8601 毫秒 + ``Z``）。"""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso(value: str) -> datetime:
    """存库字符串 → 带时区的 datetime（无时区输入按 UTC 处理）。"""
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def shift(value: datetime, *, seconds: float) -> datetime:
    """时间平移（正数向后）。"""
    return value + timedelta(seconds=seconds)


def now_iso() -> str:
    """当前 UTC 时间，ISO8601 毫秒 + ``Z``。"""
    return to_iso(now_utc())

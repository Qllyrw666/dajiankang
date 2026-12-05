"""A1 审计用例：入口校验 + 同步事务落库。

约束（冻结方案）：
- 审计与业务写操作在**同一事务**内落库（``record(tx, entry)``），审计失败即操作失败；
- 记录 before / after / reason / actor / auth_method / ip / ua / request_id；
- **不记录**密码、令牌明文、连接串、问题原文 —— 这里做**入口兜底**：
  命中禁止键名或嵌套值即抛 ``ValidationError``（宁可让操作失败，也不落脏审计）。
"""

from __future__ import annotations

from typing import Any, Mapping

from contexts.ops_console.domain.errors import ValidationError
from contexts.ops_console.domain.ports import AuditPort

__all__ = ["AuditService", "FORBIDDEN_AUDIT_KEYS"]

#: 禁止出现在审计里的键名（小写比较；覆盖常见命名）
FORBIDDEN_AUDIT_KEYS: frozenset[str] = frozenset(
    {
        "password",
        "new_password",
        "current_password",
        "password_hash",
        "password_salt",
        "token",
        "token_plaintext",
        "api_token",
        "api_key",
        "secret",
        "connection_string",
        "question",
        "raw_question",
    }
)


def _scan(value: Any, path: str) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            name = str(key).lower()
            if name in FORBIDDEN_AUDIT_KEYS:
                raise ValidationError(f"审计不得包含敏感字段：{path}.{key}")
            _scan(item, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _scan(item, f"{path}[{index}]")


class AuditService:
    """审计用例：校验后委托 :class:`AuditPort`。"""

    def __init__(self, port: AuditPort) -> None:
        self._port = port

    def record(self, tx: Any, entry: Mapping[str, Any]) -> None:
        """在调用方事务里写一条审计；含敏感字段直接失败。"""
        _scan(entry, "entry")
        self._port.record(tx, entry)

    def count_denied_logins(self, *, username: str, ip: str, since: str) -> int:
        """登录锁定判定依据（读，不占事务）。"""
        return self._port.count_denied_logins(username=username, ip=ip, since=since)

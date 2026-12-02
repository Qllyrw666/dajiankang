"""基础设施层统一异常（S2）。

设计约束（14.15 / NFR-USE-04 / ACC-030/031）：
- 异常对外只携带**用户可见**的固定提示文本；
- 不携带原始异常对象、堆栈、Cypher 语句、内部模块名、密钥、数据库连接串；
- 内部细节只由调用方写入日志（日志已挂载 SecretRedactingFilter 脱敏）；
- 上层（S5 降级链）只需捕获 InfrastructureError 即可判断"依赖不可用"。
"""

from __future__ import annotations

from typing import Any

DEFAULT_INFRA_MESSAGE = "服务暂时不可用，请稍后重试。"
UNSAFE_QUERY_MESSAGE = "该查询包含不被允许的操作，系统已拒绝执行。"


class InfrastructureError(Exception):
    """所有基础设施适配器的对外异常基类。"""

    def __init__(self, message: str = DEFAULT_INFRA_MESSAGE, *, code: str = "INFRA_ERROR") -> None:
        super().__init__(message)
        self.message = message
        self.code = code

    def __str__(self) -> str:
        return self.message


class ServiceUnavailableError(InfrastructureError):
    """依赖（Neo4j / Milvus / 模型 / LLM）不可用或超时，对应第 12 章降级。

    ``ingest_result`` / ``deleted_sources`` 默认是空值，仅当文献入库在
    「旧记录已删、新记录写入失败」时由 ``DocumentStore`` 填充（修复 1），
    便于上层如实交代已删除的来源。此处用 ``Any`` 避免 errors 反向依赖
    document_store（会形成循环导入）。
    """

    ingest_result: Any = None
    deleted_sources: tuple[str, ...] = ()

    def __init__(self, message: str = DEFAULT_INFRA_MESSAGE) -> None:
        super().__init__(message, code="SERVICE_UNAVAILABLE")


class UnsafeQueryError(InfrastructureError):
    """只读约束被触发：试图执行写操作或不安全语句。"""

    def __init__(self, message: str = UNSAFE_QUERY_MESSAGE) -> None:
        super().__init__(message, code="UNSAFE_QUERY")


class ConfigurationError(InfrastructureError):
    """配置缺失（如模型路径不存在、密钥为空），用于快速失败与 ping 降级。"""

    def __init__(self, message: str = DEFAULT_INFRA_MESSAGE) -> None:
        super().__init__(message, code="CONFIGURATION_ERROR")


__all__ = [
    "InfrastructureError",
    "ServiceUnavailableError",
    "UnsafeQueryError",
    "ConfigurationError",
    "DEFAULT_INFRA_MESSAGE",
    "UNSAFE_QUERY_MESSAGE",
]

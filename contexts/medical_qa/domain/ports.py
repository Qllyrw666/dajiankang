"""领域端口（Ports）：基础设施层要实现的能力契约。

依赖倒置：领域层只定义 Protocol，不 import neo4j / pymilvus / langchain / fastapi。
S2~S5 分别提供对应适配器；单元测试可用内存假实现。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .enums import ReliabilityLevel
from .value_objects import Evidence, EvidenceBundle, Intent, Question
from .entities import Answer


@runtime_checkable
class KnowledgeGraphPort(Protocol):
    """结构化大健康知识（Neo4j，只读）。S4 实现。"""

    def query(self, intent: Intent, limit: int = 10) -> list[Evidence]:
        """按 18 类固定意图查询图谱；不得执行任何写操作。"""
        ...

    def ping(self) -> bool:
        """健康检查（FR-030）。"""
        ...


@runtime_checkable
class DocumentRetrievalPort(Protocol):
    """非结构化医学资料（Milvus Lite 混合检索）。S3 实现。"""

    def search(self, question: str, top_k: int = 5) -> list[Evidence]:
        ...

    def ping(self) -> bool:
        ...


@runtime_checkable
class LlmPort(Protocol):
    """OpenAI 兼容大模型。S2 实现。"""

    def chat(self, system: str, user: str) -> str:
        ...

    def ping(self) -> bool:
        ...


@runtime_checkable
class CachePort(Protocol):
    """重复问题缓存（FR-028/029）。S5 实现；故障不得影响问答（12.4）。"""

    def get(self, key: str) -> Answer | None:
        ...

    def set(self, key: str, value: Answer) -> None:
        ...

    def ping(self) -> bool:
        ...


@runtime_checkable
class ReliabilityCheckerPort(Protocol):
    """FR-023：回答依据检查。异常时返回 UNKNOWN，不得声称已确认（12.5）。"""

    def check(self, answer_text: str, evidence: EvidenceBundle) -> ReliabilityLevel:
        ...


@runtime_checkable
class IntentRecognizerPort(Protocol):
    """可选的 LLM 兜底意图识别；规则识别失败时由应用层调用。"""

    def recognize(self, question: Question) -> Intent | None:
        ...

    def ping(self) -> bool:
        ...


__all__ = [
    "KnowledgeGraphPort",
    "DocumentRetrievalPort",
    "LlmPort",
    "CachePort",
    "ReliabilityCheckerPort",
    "IntentRecognizerPort",
]

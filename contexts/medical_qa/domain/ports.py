"""领域端口（Ports）：基础设施层要实现的能力契约。

依赖倒置：领域层只定义 Protocol，不 import neo4j / pymilvus / langchain / fastapi。
S2~S5 分别提供对应适配器；单元测试可用内存假实现。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from .enums import ReliabilityLevel
from .value_objects import Evidence, EvidenceBundle, HealthEntity, Intent, Question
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
class SubgraphKnowledgePort(Protocol):
    """按「实体 + 信息面」查询实体周围子图（可选能力，S4 增强实现）。

    与 ``KnowledgeGraphPort`` **刻意分开**：既有端口只认 18 类 ``Intent``，
    是冻结契约；本协议是增强层，未注入时应用层按"无此能力"处理，
    不影响任何既有替身与实现（``runtime_checkable`` 的 isinstance 只查成员存在性）。
    """

    def query_subgraph(
        self,
        *,
        entities: Sequence[HealthEntity],
        facets: Sequence[str],
        hops: int = 2,
        limit: int = 40,
        deadline_at: float = 0.0,
    ) -> list[Evidence]:
        """返回带三元组语义的证据；空结果返回 ``[]``，不得编造。"""
        ...


@runtime_checkable
class DocumentMultiQueryPort(Protocol):
    """一次编码多条查询变体的文献检索（可选能力）。

    编排层只在注入了本能力时调用；未注入时保持"一次 ``search``"的既有行为，
    因此既有调用次数断言不受影响。
    """

    def search_many(
        self,
        queries: Sequence[str],
        top_k: int = 8,
        deadline_at: float = 0.0,
    ) -> list[Evidence]:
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
    "SubgraphKnowledgePort",
    "DocumentRetrievalPort",
    "DocumentMultiQueryPort",
    "LlmPort",
    "CachePort",
    "ReliabilityCheckerPort",
    "IntentRecognizerPort",
]

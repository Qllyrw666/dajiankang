"""S5：LangGraph 问答状态（``QAState``）与运行时依赖契约。

分层约束：
- 本模块只依赖 ``domain``（值对象 / 枚举 / 端口）与标准库、``langgraph`` 框架；
- **不 import 任何 infrastructure 具体实现**，具体适配器由组合根注入；
- ``domain`` 与端口签名保持不变（S1 冻结）。

``EntityHintsPort`` 是应用层内部契约（S4 的 ``GraphEntityResolver`` 通过组合根适配），
不新增到 domain 端口，避免改动已冻结的领域接口。
"""

from __future__ import annotations

from typing import Callable, Protocol, Required, TypedDict, runtime_checkable

from contexts.medical_qa.domain.enums import DegradeReason, ReliabilityLevel
from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.domain.ports import (
    CachePort,
    DocumentRetrievalPort,
    IntentRecognizerPort,
    KnowledgeGraphPort,
    LlmPort,
    ReliabilityCheckerPort,
)
from contexts.medical_qa.domain.services import RuleBasedIntentRecognizer
from contexts.medical_qa.domain.value_objects import (
    EvidenceBundle,
    HealthEntity,
    Intent,
    QuerySafety,
    Question,
)


@runtime_checkable
class EntityHintsPort(Protocol):
    """实体识别增强能力（S4 图谱解析器适配）；故障应返回空 tuple，不抛。"""

    def resolve(self, question: Question | str) -> tuple[HealthEntity, ...]:
        ...


class QAState(TypedDict, total=False):
    """贯穿状态图的问答状态；字段均为领域对象或简单值，不含内部异常对象。

    ``Required`` 标注的是 ``QAService.ask()`` 初始化时必定写入、或图结构保证
    在任何节点访问前已由上游节点写入的字段（``intent`` 由 ``understand`` 写入，
    后续节点才读取）；其余字段由节点按需增量补充。
    """

    raw_question: str
    question: Required[Question]
    safety: QuerySafety
    entity_hints: tuple[HealthEntity, ...]
    intent: Required[Intent]
    evidence: Required[EvidenceBundle]
    retrieval_plan: Required[list[str]]
    answer_text: Required[str]
    answer: Required[Answer | None]
    reliability: Required[ReliabilityLevel]
    degrade_reasons: Required[list[DegradeReason]]
    notices: Required[list[str]]
    cache_key: Required[str]
    cache_hit: Required[bool]
    # 内部标记（不写入 Answer、不返回给用户），仅用于编排分支判断
    internal_flags: Required[list[str]]


class QADependencies:
    """组合根注入的端口集合；应用层只按这些契约调用，不关心具体实现。"""

    def __init__(
        self,
        *,
        kg: KnowledgeGraphPort,
        documents: DocumentRetrievalPort,
        llm: LlmPort,
        cache: CachePort,
        reliability: ReliabilityCheckerPort,
        intent_fallback: IntentRecognizerPort,
        entity_hints: EntityHintsPort,
        recognizer: RuleBasedIntentRecognizer | None = None,
        kb_version_provider: Callable[[], str] | None = None,
        cache_key_prefix: str = "medical_qa:answer:",
        health_disclaimer: str = "",
        insufficient_notice: str = "",
        llm_confidence_threshold: float = 0.7,
        kg_limit: int = 10,
        document_top_k: int = 5,
        health_ping_timeout_seconds: float = 2.0,
    ) -> None:
        self.kg = kg
        self.documents = documents
        self.llm = llm
        self.cache = cache
        self.reliability = reliability
        self.intent_fallback = intent_fallback
        self.entity_hints = entity_hints
        self.recognizer = recognizer or RuleBasedIntentRecognizer()
        self.kb_version_provider = kb_version_provider or (lambda: "")
        self.cache_key_prefix = cache_key_prefix
        self.health_disclaimer = health_disclaimer
        self.insufficient_notice = insufficient_notice
        self.llm_confidence_threshold = float(llm_confidence_threshold)
        self.kg_limit = int(kg_limit)
        self.document_top_k = int(document_top_k)
        self.health_ping_timeout_seconds = float(health_ping_timeout_seconds)


__all__ = ["QAState", "QADependencies", "EntityHintsPort"]

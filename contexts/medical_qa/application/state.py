"""S5：LangGraph 问答状态（``QAState``）与运行时依赖契约。

分层约束：
- 本模块只依赖 ``domain``（值对象 / 枚举 / 端口）与标准库、``langgraph`` 框架；
- **不 import 任何 infrastructure 具体实现**，具体适配器由组合根注入；
- ``domain`` 与端口签名保持不变（S1 冻结）。

``EntityHintsPort`` 是应用层内部契约（S4 的 ``GraphEntityResolver`` 通过组合根适配），
不新增到 domain 端口，避免改动已冻结的领域接口。
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from typing import Callable, Protocol, Required, TypedDict, runtime_checkable

from contexts.medical_qa.application.conversation import (
    ConversationContext,
    ConversationMemoryPort,
)
from contexts.medical_qa.domain.enums import DegradeReason, ReliabilityLevel
from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.domain.ports import (
    CachePort,
    DocumentMultiQueryPort,
    DocumentRetrievalPort,
    IntentRecognizerPort,
    KnowledgeGraphPort,
    LlmPort,
    ReliabilityCheckerPort,
    SubgraphKnowledgePort,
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

    def known_names(self, label: str) -> tuple[str, ...]:
        """某标签下的实体全名（名称守卫的白名单来源；取不到返回空 tuple）。

        守卫按「面向的目标标签」取名称（科室 54 / 药品 3,828 / 检查 3,353），
        而不是全库 35,000 个名称——否则正常表述里的相关疾病名会被成批误判。
        """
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
    # --- P0 多轮会话记忆（历史只用于理解问题，绝不进入 EvidenceBundle）---
    session_id: str | None
    memory_context: ConversationContext | None
    #: 本轮问题在**原文**上的实体识别结果（改写前），remember/继承/intent 判定共用
    raw_hints: tuple[HealthEntity, ...] | None
    #: 是否改写过（用于 debug 头与单测断言）
    standalone_question: str
    rewrite_applied: bool
    rewrite_method: str
    new_subject: bool
    #: 裸省略句里出现的新主体（已知实体才有 hints，可继承上一轮固定意图）
    bare_new_subject: bool
    # 内部标记（不写入 Answer、不返回给用户），仅用于编排分支判断
    internal_flags: Required[list[str]]
    #: S8a 组合链：命中的链名（空串 = 未命中，走原有 18 类 / 开放路径）
    chain_key: str
    #: P0-5 分段耗时（毫秒）：节点名 → 耗时。只用于日志 / Server-Timing，不参与决策。
    stage_ms: dict[str, float]


class QADependencies:
    """组合根注入的端口集合；应用层只按这些契约调用，不关心具体实现。

    生命周期（批 3）：应用层不知道端口背后的资源（Neo4j 驱动 / Redis 连接池 /
    Milvus 句柄），因此**由组合根把需要释放的资源登记到 ``resources``**，
    ``close()`` 时逆序统一释放。登记去重（同一对象只关一次），关闭异常静默，
    关闭幂等 —— 服务可以在 lifespan 退出、测试 teardown 里重复调用。
    """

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
        resources: Iterable[object] | None = None,
        # --- v5 增强层（能力 = 端口是否注入；None 表示关闭，行为与旧版一致）---
        kg_subgraph: SubgraphKnowledgePort | None = None,
        documents_multi: DocumentMultiQueryPort | None = None,
        answer_pipeline_version: str = "",
        retrieval_budget_seconds: float = 0.0,
        subgraph_limit: int = 40,
        document_multi_top_k: int = 8,
        # --- P0 多轮会话记忆（None = 未配置：单轮行为，逐字节不变）---
        memory: ConversationMemoryPort | None = None,
        memory_prompt_turns: int = 3,
        memory_prompt_char_budget: int = 300,
        # --- S8a 组合链（默认关闭：不配置即完全走原有路径，行为逐字节不变）---
        chain_enabled: bool = False,
        chain_top_n: int = 2,
        chain_hop1_limit: int = 6,
        chain_per_mid: int = 5,
        chain_evidence_max: int = 12,
        # --- 回答长度 / 证据预算（P0-2：由组合根从 settings 注入）---
        answer_max_chars: int = 450,
        evidence_char_budget: int = 3500,
        evidence_max_item_chars: int = 400,
        evidence_max_items: int = 20,
        # --- 预热就绪探针（P0-4）：None = 未知/未启用，视为已就绪 ---
        warmup_done: Callable[[], bool] | None = None,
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
        # v5：能力由端口注入表达，不设布尔开关（避免"配置开了但漏透传"）
        self.kg_subgraph = kg_subgraph
        self.documents_multi = documents_multi
        self.answer_pipeline_version = str(answer_pipeline_version or "")
        self.retrieval_budget_seconds = float(retrieval_budget_seconds or 0.0)
        self.subgraph_limit = int(subgraph_limit)
        self.document_multi_top_k = int(document_multi_top_k)
        # memory 为 None 时：recall/rewrite/remember 全部空转，单轮链路逐字节不变。
        self.memory = memory
        self.memory_prompt_turns = max(1, int(memory_prompt_turns))
        self.memory_prompt_char_budget = max(0, int(memory_prompt_char_budget))
        # S8a：组合链的能力开关与预算（默认关闭，等价于改造前行为）
        self.chain_enabled = bool(chain_enabled)
        self.chain_top_n = max(1, int(chain_top_n))
        self.chain_hop1_limit = max(1, int(chain_hop1_limit))
        self.chain_per_mid = max(1, int(chain_per_mid))
        self.chain_evidence_max = max(1, int(chain_evidence_max))
        # 回答长度 / 证据预算（P0-2）：组合根从 settings 注入，应用层只消费
        self.answer_max_chars = max(120, int(answer_max_chars))
        self.evidence_char_budget = max(500, int(evidence_char_budget))
        self.evidence_max_item_chars = max(80, int(evidence_max_item_chars))
        self.evidence_max_items = max(1, int(evidence_max_items))
        # 预热就绪探针：返回 False 时检索节点跳过文献（只答图谱），避免首问
        # 与 BGE-M3 冷加载抢同一份权重（实测首问 9.7s → 秒级）。
        self.warmup_done = warmup_done
        self._resources: list[object] = []
        self._close_lock = threading.Lock()
        self._closed = False
        for resource in resources or ():
            self.register_resource(resource)

    @property
    def closed(self) -> bool:
        return self._closed

    def register_resource(self, resource: object) -> None:
        """登记随服务一起释放的资源；同一对象重复登记只保留一份。"""
        for existing in self._resources:
            if existing is resource:
                return
        self._resources.append(resource)

    def close(self) -> None:
        """逆序释放已登记的资源；幂等、异常静默（单个失败不阻断其余资源）。"""
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            pending = list(reversed(self._resources))
            self._resources.clear()
        for resource in pending:
            closer = getattr(resource, "close", None)
            if not callable(closer):
                continue
            try:
                closer()
            except Exception:
                pass


__all__ = ["QAState", "QADependencies", "EntityHintsPort"]

"""S5：LangGraph 状态图编排（开发计划第 55 行 / 需求第 11 章流程）。

节点链：
``cache_lookup → understand → route → retrieve → generate → reliability → finalize``

覆盖需求：
- FR-001~003：自然语言 → 对象识别 → 问题分类（规则优先 + LLM 兜底）；
- FR-004~020：18 类固定问答走结构化知识查询；
- FR-021~025：开放式问答判断是否需要资料、多来源综合、多次连续查询、
  简单问题不强制检索；
- FR-023：回答依据检查 + 依据不足/不确定性提示；
- FR-026/027 + 第 12 章：各依赖故障的降级链，内部异常绝不外泄；
- FR-028：重复问题复用结果；缓存 key 含 S3 ``kb_version``，版本变更即失效；
- FR-029 并发同问去重：**本批仅接口占位**（用户裁决），不实现锁逻辑；
- 12.7 / 第 13 章：破坏性输入在 understand 节点即拦截。

分层：只依赖 ``domain`` / ``application`` / ``fallback`` 与 ``langgraph`` 框架，
不 import 任何 infrastructure 具体实现（适配器由组合根注入 ``QADependencies``）。
"""

from __future__ import annotations

import hashlib
from typing import Any

from langgraph.graph import END, START, StateGraph

from config.logging_config import get_logger

from contexts.medical_qa.application.answer_generator import (
    AnswerGenerationError,
    GroundedAnswerGenerator,
)
from contexts.medical_qa.application.state import QAState, QADependencies
from contexts.medical_qa.domain.enums import (
    DegradeReason,
    EntityType,
    QueryType,
    ReliabilityLevel,
)
from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.domain.evidence_rules import evidence_targets_subject
from contexts.medical_qa.domain.value_objects import (
    EvidenceBundle,
    HealthEntity,
    Intent,
    Question,
)
from contexts.medical_qa.fallback.chain import FallbackChain

logger = get_logger(__name__)

__all__ = ["build_graph", "QAService", "make_cache_key"]

_DIRECT_ANSWER_TEXT = "您好，我是大健康信息问答助手。您可以咨询疾病、症状、用药、饮食或检查相关问题。"

# 10.2 默认规则会把「只给了疾病名」的问题判为疾病—描述；但含综合分析/文献资料
# 等开放式信号的问题应走 FR-021/022 多来源综合。此处只在**规则未命中关键词**
# （低置信度默认结果）时生效，不改 domain 规则，也不影响 18 类固定问答。
_OPEN_QUESTION_SIGNALS: tuple[str, ...] = (
    "综合分析", "结合资料", "相关资料", "查资料", "文献资料",
    "系统介绍", "详细分析", "多方面", "综合评估", "有哪些资料",
)
_DEFAULT_RULE_CONFIDENCE = 0.6


def make_cache_key(question: str, kb_version: str, prefix: str = "medical_qa:answer:") -> str:
    """缓存 key = 前缀 + 知识库版本 + 归一化问题的 SHA256（版本变更即失效）。"""
    normalized = " ".join((question or "").split())
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return f"{prefix}{kb_version}:{digest}"


class QAService:
    """应用层用例入口：``ask(raw_question) -> Answer``。"""

    def __init__(
        self,
        deps: QADependencies,
        *,
        fallback: FallbackChain | None = None,
        generator: GroundedAnswerGenerator | None = None,
    ) -> None:
        self._deps = deps
        self._fallback = fallback or FallbackChain(
            health_disclaimer=deps.health_disclaimer,
            insufficient_notice=deps.insufficient_notice,
        )
        self._generator = generator or GroundedAnswerGenerator(deps.llm)
        self._graph = build_graph(deps, fallback=self._fallback, generator=self._generator)

    @property
    def dependencies(self) -> QADependencies:
        """已装配的端口集合（只读用途：启动预热 / 运维观测）。"""
        return self._deps

    def ask(self, raw_question: str) -> Answer:
        """执行状态图；任何未预期异常都收敛为固定服务提示（FR-027）。"""
        try:
            question = Question.of(raw_question, max_length=200)
        except Exception as exc:
            logger.warning("问题构造失败: %s", type(exc).__name__)
            return self._fallback.rejected()

        try:
            result: dict[str, Any] = self._graph.invoke(
                {
                    "raw_question": raw_question,
                    "question": question,
                    "evidence": EvidenceBundle(),
                    "retrieval_plan": [],
                    "answer_text": "",
                    "answer": None,
                    "reliability": ReliabilityLevel.UNKNOWN,
                    "degrade_reasons": [],
                    "notices": [],
                    "cache_key": "",
                    "cache_hit": False,
                    "internal_flags": [],
                }
            )
            answer = result.get("answer")
            if isinstance(answer, Answer):
                return answer
            return self._fallback.service_unavailable()
        except Exception as exc:
            # 只记异常类型，绝不把堆栈 / 内部错误返回给用户
            logger.error("问答流程异常，返回服务提示: %s", type(exc).__name__)
            return self._fallback.service_unavailable()

    def health(self) -> dict[str, bool]:
        """FR-030：各依赖健康状态；单项失败不影响其他项。"""

        def _safe_ping(obj: Any) -> bool:
            try:
                return bool(obj.ping())
            except Exception:
                return False

        return {
            "knowledge_graph": _safe_ping(self._deps.kg),
            "documents": _safe_ping(self._deps.documents),
            "llm": _safe_ping(self._deps.llm),
            "cache": _safe_ping(self._deps.cache),
        }


def build_graph(
    deps: QADependencies,
    *,
    fallback: FallbackChain | None = None,
    generator: GroundedAnswerGenerator | None = None,
) -> Any:
    """构建并编译状态图；节点以闭包捕获依赖，全部异常在节点内降级。"""
    fb = fallback or FallbackChain(
        health_disclaimer=deps.health_disclaimer,
        insufficient_notice=deps.insufficient_notice,
    )
    gen = generator or GroundedAnswerGenerator(deps.llm)

    # ---------------- 节点 ----------------

    def cache_lookup(state: QAState) -> dict:
        """FR-028：命中直接返回；12.4 缓存故障完全不影响问答。"""
        question = state["question"]
        try:
            kb_version = str(deps.kb_version_provider() or "")
            key = make_cache_key(question.normalized, kb_version, deps.cache_key_prefix)
            cached = deps.cache.get(key)
        except Exception as exc:
            logger.warning("缓存读取异常，跳过缓存: %s", type(exc).__name__)
            return {"cache_key": "", "cache_hit": False, "answer": None}
        if isinstance(cached, Answer):
            return {"cache_key": key, "cache_hit": True, "answer": cached}
        return {"cache_key": key, "cache_hit": False, "answer": None}

    def understand(state: QAState) -> dict:
        """安全判定 → 实体识别 → 规则意图 → 低置信度时 LLM 兜底。"""
        question = state["question"]
        flags: list[str] = list(state.get("internal_flags") or [])

        safety = deps.recognizer.assess(question)
        if safety.is_rejected:
            return {
                "safety": safety,
                "intent": Intent(
                    query_type=QueryType.REJECTED,
                    subject=HealthEntity("", EntityType.UNKNOWN),
                    raw_question=question.normalized,
                ),
                "entity_hints": (),
                "internal_flags": flags + ["rejected"],
            }

        try:
            hints = tuple(deps.entity_hints.resolve(question))
        except Exception as exc:
            logger.warning("实体识别增强不可用，跳过: %s", type(exc).__name__)
            hints = ()

        intent = deps.recognizer.recognize(question, hints)
        # FR-024：寒暄/简单问题由规则确定性地判为 DIRECT_ANSWER（默认置信度 0.6），
        # 这类问题不需要也不应该再让 LLM 改写路线——否则真实 LLM 常把它判成
        # open_question，导致多一次模型调用 + 文献检索（ACC-017 退化为慢速检索）。
        if (
            intent.query_type is not QueryType.DIRECT_ANSWER
            and intent.confidence < deps.llm_confidence_threshold
        ):
            try:
                llm_intent = deps.intent_fallback.recognize(question)
                if llm_intent is not None:
                    intent = llm_intent
                    # F2：规则没认出、靠 LLM 兜底才落到固定类（如「日常饮食应该注意什么」
                    # 被判成疾病—忌吃）。这类问题本质是开放式，补一次文献检索，避免
                    # 只拿图谱几条裸词条作答。
                    if intent.query_type.is_fixed:
                        flags = flags + ["llm_intent"]
            except Exception as exc:
                logger.warning("LLM 意图兜底异常，保留规则结果: %s", type(exc).__name__)

        # FR-021/022：开放式信号词命中且是低置信度默认结果时，改为多来源综合。
        # 只影响「规则未命中关键词」的问题，不改 domain 规则、不影响 18 类固定问答。
        if (
            intent.query_type.is_fixed
            and intent.confidence <= _DEFAULT_RULE_CONFIDENCE
            and any(sig in question.normalized for sig in _OPEN_QUESTION_SIGNALS)
        ):
            intent = Intent(
                query_type=QueryType.OPEN_QUESTION,
                subject=intent.subject,
                food_relation=intent.food_relation,
                confidence=intent.confidence,
                raw_question=question.normalized,
            )
        return {
            "safety": safety,
            "entity_hints": hints,
            "intent": intent,
            "internal_flags": flags,
        }

    def route(state: QAState) -> dict:
        """FR-024：分类 / 路由 / 判断是否需要查资料；简单问题直答、非法查询拒绝。"""
        intent = state["intent"]
        qt = intent.query_type
        flags = list(state.get("internal_flags") or [])

        if qt is QueryType.REJECTED:
            return {"retrieval_plan": [], "internal_flags": flags + ["rejected"]}
        if qt is QueryType.DIRECT_ANSWER:
            return {"retrieval_plan": [], "internal_flags": flags + ["direct"]}
        if qt.is_fixed:
            # 18 类固定问答：结构化知识优先；空结果时由 retrieve 尝试文献（12.6）。
            # F2：意图来自 LLM 兜底时补文献，避免「规则没认出 → 固定类 → 只查图谱」。
            plan = ["kg", "document"] if "llm_intent" in flags else ["kg"]
            return {"retrieval_plan": plan, "internal_flags": flags}
        # 开放式问答：多来源综合 + 多次连续查询（FR-021/022/025）
        return {"retrieval_plan": ["kg", "document"], "internal_flags": flags}

    def retrieve(state: QAState) -> dict:
        """按计划查询；单依赖故障继续用其他来源，绝不伪造结果（12.1/12.2/12.6）。"""
        plan: list[str] = list(state.get("retrieval_plan") or [])
        flags = list(state.get("internal_flags") or [])
        if not plan or "rejected" in flags or "direct" in flags:
            return {"evidence": state.get("evidence") or EvidenceBundle()}

        bundle = EvidenceBundle()
        reasons: list[DegradeReason] = list(state.get("degrade_reasons") or [])
        intent = state["intent"]
        question = state["question"]

        if "kg" in plan:
            try:
                bundle.extend(deps.kg.query(intent, limit=deps.kg_limit))
            except Exception as exc:
                logger.warning("知识图谱查询失败，尝试其他来源: %s", type(exc).__name__)
                reasons.append(DegradeReason.KG_UNAVAILABLE)

        # FR-025 多次连续查询：图谱命中后，用图谱结论增强文献检索词
        doc_query = question.normalized
        if "document" in plan and bundle.items:
            kg_terms = " ".join(e.content for e in bundle.top(2))[:120]
            doc_query = f"{question.normalized} {kg_terms}".strip()

        # 固定类图谱空结果时也尝试文献（12.6「可以尝试其他可用的信息来源」）
        need_document = "document" in plan or (intent.query_type.is_fixed and bundle.is_empty)
        if need_document:
            try:
                bundle.extend(deps.documents.search(doc_query, top_k=deps.document_top_k))
            except Exception as exc:
                logger.warning("文献检索失败，使用已有信息: %s", type(exc).__name__)
                reasons.append(DegradeReason.DOCUMENT_UNAVAILABLE)

        if bundle.is_empty:
            reasons.append(DegradeReason.EMPTY_RESULT)
        return {"evidence": bundle, "degrade_reasons": reasons}

    def generate(state: QAState) -> dict:
        """生成回答；失败交给降级链做模板回答（12.3 / FR-026）。"""
        flags = list(state.get("internal_flags") or [])
        if "rejected" in flags:
            return {"answer_text": ""}
        if "direct" in flags:
            return {"answer_text": _DIRECT_ANSWER_TEXT}

        bundle: EvidenceBundle = state.get("evidence") or EvidenceBundle()
        if bundle.is_empty:
            return {"answer_text": ""}
        reasons = list(state.get("degrade_reasons") or [])
        try:
            text = gen.generate(state["question"].normalized, state["intent"], bundle)
            return {"answer_text": text}
        except AnswerGenerationError:
            if DegradeReason.LLM_FAILED not in reasons:
                reasons.append(DegradeReason.LLM_FAILED)
            return {"answer_text": "", "degrade_reasons": reasons}

    def reliability_check(state: QAState) -> dict:
        """FR-023 / 12.5：依据检查；检查失败返回 UNKNOWN 且不阻断问答。

        简单问题直答（FR-024）不依赖外部资料，无需也不应进行依据检查，
        否则会把寒暄错误标记为「依据不足」。
        """
        flags = list(state.get("internal_flags") or [])
        if "direct" in flags or "rejected" in flags:
            return {"reliability": ReliabilityLevel.SUPPORTED}
        text = str(state.get("answer_text") or "")
        if not text:
            return {"reliability": ReliabilityLevel.UNKNOWN}
        bundle: EvidenceBundle = state.get("evidence") or EvidenceBundle()
        reasons = list(state.get("degrade_reasons") or [])
        # F1：可靠性检查只做「回答 ↔ 证据」覆盖度，无法识别「证据不指向本次主体」
        # （如问量子纠缠综合征却召回代谢综合征文献）。仅在**无任何降级**时启用该判定：
        # 已降级（如图谱故障改用文献）的回答已有明确提示，不能因文献没写病名再压状态。
        degraded = any(r is not DegradeReason.NONE for r in reasons)
        if (
            not bundle.is_empty
            and not degraded
            and not evidence_targets_subject(bundle, state["intent"].subject)
        ):
            return {"reliability": ReliabilityLevel.UNSUPPORTED}
        try:
            level = deps.reliability.check(text, bundle)
        except Exception as exc:
            logger.warning("依据检查异常，按 UNKNOWN 处理: %s", type(exc).__name__)
            level = ReliabilityLevel.UNKNOWN
            if DegradeReason.RELIABILITY_CHECK_FAILED not in reasons:
                reasons.append(DegradeReason.RELIABILITY_CHECK_FAILED)
        return {"reliability": level, "degrade_reasons": reasons}

    def finalize(state: QAState) -> dict:
        """降级链收敛为 Answer，并写缓存（缓存故障静默、不影响问答）。"""
        flags = list(state.get("internal_flags") or [])
        intent = state["intent"]
        bundle: EvidenceBundle = state.get("evidence") or EvidenceBundle()

        if "rejected" in flags:
            answer = fb.rejected()
        else:
            answer = fb.assemble(
                intent=intent,
                evidence=bundle,
                generated_text=str(state.get("answer_text") or ""),
                reliability=state.get("reliability") or ReliabilityLevel.UNKNOWN,
                degrade_reasons=list(state.get("degrade_reasons") or []),
                cache_hit=bool(state.get("cache_hit")),
            )

        # 只缓存可复用的稳定回答；降级 / 拒绝 / 服务不可用不写入
        if answer.status.value == "ok" and not answer.degraded and state.get("cache_key"):
            try:
                deps.cache.set(str(state["cache_key"]), answer)
            except Exception as exc:
                logger.warning("缓存写入异常，忽略: %s", type(exc).__name__)
        return {"answer": answer}

    # ---------------- 图结构 ----------------
    builder: StateGraph = StateGraph(QAState)
    builder.add_node("cache_lookup", cache_lookup)
    builder.add_node("understand", understand)
    builder.add_node("route", route)
    builder.add_node("retrieve", retrieve)
    builder.add_node("generate", generate)
    builder.add_node("reliability", reliability_check)
    builder.add_node("finalize", finalize)

    builder.add_edge(START, "cache_lookup")
    builder.add_conditional_edges(
        "cache_lookup",
        lambda s: "hit" if s.get("cache_hit") else "miss",
        {"hit": END, "miss": "understand"},
    )
    builder.add_edge("understand", "route")
    builder.add_conditional_edges(
        "route",
        lambda s: "shortcut" if (
            "rejected" in (s.get("internal_flags") or [])
            or "direct" in (s.get("internal_flags") or [])
        ) else "retrieve",
        {"shortcut": "generate", "retrieve": "retrieve"},
    )
    builder.add_edge("retrieve", "generate")
    builder.add_edge("generate", "reliability")
    builder.add_edge("reliability", "finalize")
    builder.add_edge("finalize", END)
    return builder.compile()

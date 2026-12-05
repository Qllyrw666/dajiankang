"""S5：LangGraph 状态图编排（开发计划第 55 行 / 需求第 11 章流程）。

节点链（P1 缓存前移后）：
``guard → cache_lookup → recall → rewrite → understand → inherit → route → retrieve
→ generate → reliability → finalize → remember``

记忆只用于「理解问题」：``rewrite`` 产出独立问题、``inherit`` 继承上一轮的固定类意图，
其余节点拿到的仍是本轮自己的问题与证据；``remember`` 落库失败静默，绝不进入证据链。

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
import time
from typing import Any

from langgraph.graph import END, START, StateGraph

from config.logging_config import get_logger

from contexts.medical_qa.application.answer_generator import (
    AnswerGenerationError,
    GroundedAnswerGenerator,
)
from contexts.medical_qa.application.aspect import (
    DATA_GAP_FACETS,
    STRONG_ASPECTS,
    aspect_allows_documents,
    aspect_flag,
    aspect_label,
    aspect_of_flags,
    aspect_target_label,
    detect_aspect,
    evidence_covers_aspect,
    grouped_facts,
    missing_aspect_text,
)
from contexts.medical_qa.application.guards import GuardOutcome, guard_answer
from contexts.medical_qa.application.chain import chain_available, run_chain
from contexts.medical_qa.application.chain_rules import (
    chain_flag,
    chain_of_flags,
    detect_chain,
)
from contexts.medical_qa.application.evidence_gate import (
    CHAIN_PARTIAL_FLAG,
    chain_partial_text,
    refused_by_gate,
)
from contexts.medical_qa.application.grounding import (
    ASPECT_PARTIAL_FLAG,
    NO_GROUNDING_FLAG,
    judge_grounding,
    partial_text,
    refusal_text,
)
from contexts.medical_qa.application.conversation import (
    ConversationContext,
    ConversationTurn,
    RuleBasedRewriter,
    intent_from_payload,
    last_intent_payload,
)
from contexts.medical_qa.application.deadline import Deadline
from contexts.medical_qa.application.health_probe import probe_all
from contexts.medical_qa.application.state import QAState, QADependencies
from contexts.medical_qa.application.trace_view import debug_view
from contexts.medical_qa.domain.enums import (
    DegradeReason,
    EntityType,
    FoodRelation,
    QueryType,
    ReliabilityLevel,
)
from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.domain.evidence_relevance import (
    VERDICT_NONE,
    judge_evidence_relevance,
    subject_is_placeholder,
)
from contexts.medical_qa.domain.evidence_rules import evidence_targets_subject
from contexts.medical_qa.domain.facets import facets_for_intent, is_cross_type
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

# 文献型问题标记（P0-4）：命中的是"论文里才有的信息面"，18 类模板答不了。
#
# 背景：真实文献主题问题会被固定类关键词抢先命中（「治疗药物」→疾病—药品、
# 「做哪些检查」→疾病—检查、「主要结论」→疾病—描述），而固定类的检索计划
# 只有 kg，文献永远不参与（审计 D01/D14/D25/E05/E08）。更严重的是：关掉 LLM
# 意图兜底后，25 条文献用例只剩 6 条能查到文献——文献覆盖有 63% 是靠兜底续命。
#
# 处置：这些标记命中时把意图**改判成真正的 OPEN_QUESTION**（不是只往 plan 里
# 塞 document），这样 query_type、facets、检索计划三者一致。
# 不修改 domain 的关键词表，因此 18 类固定问答的契约与关键词优先级不变。
# 注意：一律用**词组**而不是「作用 / 影响 / 关系」这类单词——离线黄金集里
# 「豆腐与哪些疾病存在限制关系？」「豆腐存在推荐关系的是哪些疾病？」正是用
# 单词「关系」表达食品—疾病关系，单词级信号会把它们从固定类抢走（实测触发
# eval C25/C27 失败）。词组只覆盖"论文型提问"，不覆盖"关系型固定问法"。
_DOC_QUESTION_SIGNALS: tuple[str, ...] = (
    "研究", "指南", "进展", "机制", "预后", "文献", "证据", "试验", "综述",
    "系统评价", "荟萃", "meta分析", "队列", "随机对照", "转归", "疗效",
    "有什么作用", "起什么作用", "治疗作用", "作用机制",
    "有什么影响", "有何影响", "如何影响", "影响因素", "受哪些因素", "如何根据",
    "有什么关系", "有何关系", "关系如何",
    "有什么特点", "有何特点", "有什么特征", "有什么意义", "有何意义",
    "有什么变化", "有何变化", "效果如何", "疗效如何",
    "如何管理", "如何选择", "如何改善", "如何促进", "如何估算", "如何重构",
    "怎么控制",
)
_DEFAULT_RULE_CONFIDENCE = 0.6

# 必须**每次**同时查图谱与文献的固定问答类型（用户裁决：症状→疾病）。
# 图谱侧只返回疾病名裸词条，单源无法回答「是什么情况」；文献侧提供补充/佐证。
# 其余 17 类保持单源优先（零性能回退），空结果时仍按 12.6 回落文献。
_MULTI_SOURCE_FIXED_TYPES: frozenset[QueryType] = frozenset({QueryType.SYMPTOM_DISEASES})


def _guard_text(
    text: str,
    bundle: EvidenceBundle,
    aspect: str,
    names_provider: object = None,
) -> GuardOutcome:
    """对生成文本跑证据守卫；名称白名单按面向的目标标签取（取不到就只查数值）。"""
    evidence_text = " ".join(item.content for item in bundle.items)
    target_names: tuple[str, ...] = ()
    label = aspect_target_label(aspect) if aspect else ""
    if label and callable(names_provider):
        try:
            target_names = tuple(names_provider(label))  # type: ignore[operator]
        except Exception as exc:  # noqa: BLE001 - 守卫是增强能力，失败降级为只查数值
            logger.warning("名称白名单读取失败，本次只做数值守卫: %s", type(exc).__name__)
            target_names = ()
    return guard_answer(
        text,
        evidence_text=evidence_text,
        target_names=target_names,
        check_numbers=True,
        check_entities=bool(target_names),
    )


def _append_partial(text: str, tail: str) -> str:
    """把「某属性未收录」独立成句追加到已生成回答末尾（不并入、不删已有句子）。"""
    body = (text or "").strip()
    if not body:
        return tail
    if body[-1] not in "。！？!?；;":
        body += "。"
    return f"{body}{tail}"


def _fact_block(bundle: EvidenceBundle, aspect: str) -> str:
    """把该面向的证据按口径分组，产出 prompt 用的结构化事实块（无面向返回空串）。"""
    if not aspect:
        return ""
    return "\n".join(grouped_facts(bundle, aspect))


def _merge_unique(*bundles: EvidenceBundle) -> EvidenceBundle:
    """合并多路证据并按「来源类型 + 内容」去重（KG 与文献可能重复同一表述）。"""
    merged = EvidenceBundle()
    seen: set[tuple[str, str]] = set()
    for bundle in bundles:
        for item in bundle.items:
            key = (item.source_type.value, item.content)
            if key in seen:
                continue
            seen.add(key)
            merged.add(item)
    return merged


#: P0 规则改写器（无状态，全局复用；无 LLM 成本）
_REWRITER = RuleBasedRewriter()


def _subgraph_entities(state: QAState) -> tuple[HealthEntity, ...]:
    """子图召回的根实体：问题主体优先，再补实体提示（最多 3 个）。

    主体优先的原因：``entity_hints`` 按名称长度排序，长名字（如"上消化道出血"）
    可能只是句中修饰，不能反过来盖过真正被问的对象。

    **别名归并**（2026-12-05）：规则识别的 subject 有时取自问句原文（「眼睛发涩」），
    而实体解析给的是图谱真名（「两眼干涩」）+ 别名。两者是同一个症状，若不归并，
    多症状分支会拿到 ``["眼睛发涩", "两眼干涩"]`` 去求 ``hit == 2`` 的交集——
    库里当然没有同时包含这两个名字的疾病，结果永远是"无共同疾病"。
    """
    intent = state["intent"]
    subject = intent.subject
    hints = tuple(state.get("entity_hints") or ())
    canonical_by_alias = {
        alias: hint
        for hint in hints
        for alias in (hint.aliases or ())
        if alias and hint.name
    }

    ordered: list[HealthEntity] = []
    seen: set[tuple[str, EntityType]] = set()

    def _push(entity: HealthEntity) -> None:
        if not entity.is_identified or not entity.name:
            return
        mapped = canonical_by_alias.get(entity.name)
        if mapped is not None:
            entity = mapped
        key = (entity.name, entity.type)
        if key in seen:
            return
        seen.add(key)
        ordered.append(entity)

    _push(subject)
    for hint in hints:
        if len(ordered) >= 3:
            break
        _push(hint)
    return tuple(ordered)


def make_cache_key(
    question: str,
    kb_version: str,
    prefix: str = "medical_qa:answer:",
    pipeline_version: str = "",
) -> str:
    """缓存 key = 前缀 + 知识库版本 +（可选）管线版本 + 归一化问题 SHA256。

    ``pipeline_version`` 为空时**逐字节保持旧格式**（既有断言 ``startswith("p:v1:")``
    不受影响）；非空时插在 kb_version 之后、hash 之前，改 prompt 即自动失效旧答案。
    """
    normalized = " ".join((question or "").split())
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    version = str(pipeline_version or "")
    tail = f"{kb_version}:{version}:{digest}" if version else f"{kb_version}:{digest}"
    return f"{prefix}{tail}"


def _build_generator(deps: QADependencies) -> GroundedAnswerGenerator:
    """按依赖里的预算构造生成器（P0-2：字数 / 证据预算由组合根注入）。"""
    return GroundedAnswerGenerator(
        deps.llm,
        max_chars=deps.answer_max_chars,
        evidence_char_budget=deps.evidence_char_budget,
        max_item_chars=deps.evidence_max_item_chars,
        max_items=deps.evidence_max_items,
    )


def _with_stage(name: str, fn: Any) -> Any:
    """把节点包一层计时（P0-5）：结果里带累计 ``stage_ms``，不改变返回结构语义。"""

    def node(state: QAState) -> dict:
        started = time.perf_counter()
        out = fn(state) or {}
        elapsed = round((time.perf_counter() - started) * 1000.0, 1)
        merged = dict(state.get("stage_ms") or {})
        merged[name] = elapsed
        result = dict(out)
        # 直接写合并后的完整字典：即使 state schema 对 dict 字段是覆盖语义，
        # 每次写入的也是"历史 + 本次"，累计不会丢。
        result["stage_ms"] = merged
        return result

    return node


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
        self._generator = generator or _build_generator(deps)
        self._graph = build_graph(deps, fallback=self._fallback, generator=self._generator)

    @property
    def dependencies(self) -> QADependencies:
        """已装配的端口集合（只读用途：启动预热 / 运维观测）。"""
        return self._deps

    def __enter__(self) -> "QAService":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """释放组合根登记的底层资源（驱动 / 连接池 / 存储句柄）；幂等、不抛。"""
        try:
            self._deps.close()
        except Exception as exc:  # 关闭失败绝不外泄，进程退出不应因此报错
            logger.warning("问答服务资源释放异常: %s", type(exc).__name__)

    def ask(
        self,
        raw_question: str,
        session_id: str | None = None,
        *,
        trace: dict[str, Any] | None = None,
    ) -> Answer:
        """执行状态图；任何未预期异常都收敛为固定服务提示（FR-027）。

        ``session_id`` 为可选参数（P0 多轮会话）：不传 = 现在的单轮行为（逐字节不变）；
        记忆端口未装配（``deps.memory is None``）时同样按单轮处理。
        ``trace`` 是可选的**输出字典**（接口层用来写响应头），不改变返回类型，
        也不参与任何检索/生成决策。
        """
        out = trace if trace is not None else {}
        out["session_id"] = None
        out["standalone_question"] = ""
        out["rewrite_applied"] = False

        try:
            question = Question.of(raw_question, max_length=200)
        except Exception as exc:
            logger.warning("问题构造失败: %s", type(exc).__name__)
            return self._fallback.rejected()

        # A-3：记忆未启用时，session_id 一律视为未提供（不读不写、不回显）
        effective_session = session_id if (session_id and self._deps.memory is not None) else None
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
                    # S8a：链名（空串 = 未命中），必须显式给初始值，避免跨请求串味
                    "chain_key": "",
                    # --- P0 会话记忆：初始值必须显式给全，避免跨请求串味 ---
                    "session_id": effective_session,
                    "memory_context": None,
                    "raw_hints": None,
                    "entity_hints": None,
                    "standalone_question": "",
                    "rewrite_applied": False,
                    "rewrite_method": "none",
                    "new_subject": False,
                    "bare_new_subject": False,
                    # P0-5：分段耗时（节点名 → 毫秒），仅用于日志 / Server-Timing
                    "stage_ms": {},
                }
            )
            answer = result.get("answer")
            if isinstance(answer, Answer):
                out["session_id"] = effective_session
                out["standalone_question"] = str(result.get("standalone_question") or "")
                out["rewrite_applied"] = bool(result.get("rewrite_applied"))
                out["stage_ms"] = dict(result.get("stage_ms") or {})
                # 调试视图（白名单 5 键）：只写输出字典，不参与决策、不进缓存键
                out["debug"] = debug_view(result)
                return answer
            return self._fallback.service_unavailable()
        except Exception as exc:
            # 只记异常类型，绝不把堆栈 / 内部错误返回给用户
            logger.error("问答流程异常，返回服务提示: %s", type(exc).__name__)
            return self._fallback.service_unavailable()

    def ask_traced(
        self, raw_question: str, session_id: str | None = None
    ) -> tuple[Answer, dict[str, Any]]:
        """``ask`` 的便捷包装：同时取回本次会话调试信息（是否改写 / 改写后的问题）。"""
        trace: dict[str, Any] = {}
        answer = self.ask(raw_question, session_id, trace=trace)
        return answer, trace

    def health(self) -> dict[str, bool]:
        """FR-030：各依赖健康状态；单项失败不影响其他项。

        D-R1：四路并发探测 + 每依赖独立超时（daemon 单槽），避免单个依赖黑洞把
        就绪检查拖到分钟级，同时不产生可累积的僵尸线程（线程数恒定 ≤ 4）。
        """
        checks = {
            "knowledge_graph": self._deps.kg.ping,
            "documents": self._deps.documents.ping,
            "llm": self._deps.llm.ping,
            "cache": self._deps.cache.ping,
        }
        return probe_all(checks, self._deps.health_ping_timeout_seconds)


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
    gen = generator or _build_generator(deps)

    # ---------------- 节点 ----------------

    def guard(state: QAState) -> dict:
        """G1/G2：对**用户原文**做安全判定（改写之前、读库之前）。

        命中破坏性请求时不读记忆、不改写、不查任何数据源：直接把结论写成
        ``intent = REJECTED`` 并置 ``rejected`` 标记，图会跳到 ``generate`` → 拒答。
        """
        question = state["question"]
        flags: list[str] = list(state.get("internal_flags") or [])
        safety = deps.recognizer.assess(question)
        if not safety.is_rejected:
            return {"safety": safety}
        return {
            "safety": safety,
            "intent": Intent(
                query_type=QueryType.REJECTED,
                subject=HealthEntity("", EntityType.UNKNOWN),
                raw_question=question.normalized,
            ),
            "entity_hints": (),
            "raw_hints": (),
            "standalone_question": question.normalized,
            "internal_flags": flags + ["rejected"],
        }

    def recall(state: QAState) -> dict:
        """P0 §6.2：按 session_id 读最近 N 轮 + 工作记忆；故障降级为空，不抛。"""
        if not state.get("session_id") or deps.memory is None:
            return {"memory_context": ConversationContext()}
        if "rejected" in (state.get("internal_flags") or []):
            return {"memory_context": ConversationContext()}
        try:
            context = deps.memory.load(
                str(state["session_id"]), limit=deps.memory_prompt_turns
            )
        except Exception as exc:  # noqa: BLE001 - 记忆故障必须降级
            logger.warning("会话记忆读取失败，按无记忆处理: %s", type(exc).__name__)
            context = ConversationContext()
        if not isinstance(context, ConversationContext):
            context = ConversationContext()
        return {"memory_context": context}

    def rewrite(state: QAState) -> dict:
        """P0 §7：指代/省略改写（规则优先）；任何异常都回退原问题（R6）。

        顺带承担「实体识别只做一次」的职责：``raw_hints`` 是**原文**的识别结果，
        ``entity_hints`` 是**交给 understand** 的结果（改写成功时并入工作记忆主体）。
        """
        question = state["question"]
        try:
            raw_hints: tuple[HealthEntity, ...] = tuple(deps.entity_hints.resolve(question))
        except Exception as exc:  # noqa: BLE001
            logger.warning("实体识别增强不可用，跳过: %s", type(exc).__name__)
            raw_hints = ()

        baseline = {
            "raw_hints": raw_hints,
            "entity_hints": raw_hints,
            "standalone_question": question.normalized,
            "rewrite_applied": False,
            "rewrite_method": "none",
            "new_subject": False,
            "bare_new_subject": False,
        }
        context = state.get("memory_context")
        if not state.get("session_id") or deps.memory is None:
            return baseline
        if not isinstance(context, ConversationContext) or context.subject is None:
            return baseline
        try:
            outcome = _REWRITER.rewrite(question.normalized, context, raw_hints)
        except Exception as exc:  # noqa: BLE001 - 改写失败绝不外泄（R6）
            logger.warning("规则改写异常，回退原问题: %s", type(exc).__name__)
            return baseline

        entity_hints = raw_hints
        if outcome.applied:
            merged: list[HealthEntity] = []
            seen: set[tuple[str, EntityType]] = set()
            for hint in (context.subject, *raw_hints):
                key = (hint.name, hint.type)
                if key in seen:
                    continue
                seen.add(key)
                merged.append(hint)
            entity_hints = tuple(merged)
        return {
            "question": outcome.question,
            "raw_hints": raw_hints,
            "entity_hints": entity_hints,
            "standalone_question": outcome.standalone,
            "rewrite_applied": outcome.applied,
            "rewrite_method": outcome.method,
            "new_subject": outcome.new_subject,
            "bare_new_subject": outcome.bare_new_subject,
        }

    def cache_lookup(state: QAState) -> dict:
        """FR-028：命中直接返回；12.4 缓存故障完全不影响问答。"""
        # G4：有会话时**不查也不写**缓存（同一句话在不同上下文不能命中同一答案）。
        # 不变量：session_id ⇒ cache_key == ""（finalize 因此不会写缓存）。
        if state.get("session_id"):
            return {"cache_key": "", "cache_hit": False, "answer": None}
        question = state["question"]
        try:
            kb_version = str(deps.kb_version_provider() or "")
            key = make_cache_key(
                question.normalized,
                kb_version,
                deps.cache_key_prefix,
                deps.answer_pipeline_version,
            )
            cached = deps.cache.get(key)
        except Exception as exc:
            logger.warning("缓存读取异常，跳过缓存: %s", type(exc).__name__)
            return {"cache_key": "", "cache_hit": False, "answer": None}
        if isinstance(cached, Answer):
            return {"cache_key": key, "cache_hit": True, "answer": cached}
        return {"cache_key": key, "cache_hit": False, "answer": None}

    def understand(state: QAState) -> dict:
        """实体提示 → 规则意图 → 低置信度时 LLM 兜底。

        G1/G3：安全结论直接复用 ``guard`` 节点（对**用户原文**做的判定），此处不再
        对（可能被改写的）文本二次调用 ``assess``；实体提示优先复用 ``rewrite`` 的
        识别结果，避免同一问题 resolve 两遍（D1）。
        """
        question = state["question"]
        flags: list[str] = list(state.get("internal_flags") or [])

        safety = state.get("safety") or deps.recognizer.assess(question)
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

        hints = state.get("entity_hints")
        if hints is None:
            hints = state.get("raw_hints")
        if hints is None:
            try:
                hints = tuple(deps.entity_hints.resolve(question))
            except Exception as exc:
                logger.warning("实体识别增强不可用，跳过: %s", type(exc).__name__)
                hints = ()
        hints = tuple(hints)

        intent = deps.recognizer.recognize(question, hints)
        # v3.1：记录「规则没有命中关键词、走的是默认判定」。LLM 意图兜底会把
        # confidence 抬到阈值（0.7）以上，若 ``inherit`` 用 confidence 判断，
        # 真实服务里「那糖尿病呢」永远继承不到上一轮的 disease_drugs
        # （e2e 替身返回 None，所以单测看不出来）。
        default_intent = intent.confidence <= _DEFAULT_RULE_CONFIDENCE
        # FR-024：寒暄/简单问题由规则确定性地判为 DIRECT_ANSWER（默认置信度 0.6），
        # 这类问题不需要也不应该再让 LLM 改写路线——否则真实 LLM 常把它判成
        # open_question，导致多一次模型调用 + 文献检索（ACC-017 退化为慢速检索）。
        # v6 面向优先：一旦识别出「用户问的是哪个方面」（科室…），问题类型让位。
        # 这一步必须压在 LLM 兜底之前——否则「哪个科室治疗低钙血症」会先被
        # disease_treatment 关键词吃掉，检索拿治疗面，模型再用常识补一个科室名。
        primary_hint = next((h for h in hints if h.is_identified), None)
        # S8a 组合链：共现问法 + 主体类型匹配才认链，优先级高于 aspect 与 18 类。
        # 必须放在 detect_aspect **之前**：drugs / complications 不是强面向，
        # 规则高置信度时 aspect 会被清空（见下方 not default_intent 分支），问题留在
        # 18 类模板上，链永远不触发——这正是"能跑但演示走不到"的根因。
        chain_key = ""
        if deps.chain_enabled and primary_hint is not None and primary_hint.is_identified:
            chain_key = detect_chain(question.normalized, primary_hint.type)
            # 链 3 依赖 kg_subgraph 端口：未注入时整条链不成立，回落原路径
            if chain_key and not chain_available(deps, chain_key):
                chain_key = ""
        if chain_key:
            chain_subject = intent.subject if intent.subject.is_identified else primary_hint
            return {
                "safety": safety,
                "entity_hints": hints,
                "intent": Intent(
                    query_type=QueryType.OPEN_QUESTION,
                    subject=chain_subject,
                    food_relation=intent.food_relation,
                    confidence=intent.confidence,
                    raw_question=question.normalized,
                ),
                "chain_key": chain_key,
                "internal_flags": flags + [chain_flag(chain_key)],
            }
        aspect = detect_aspect(
            question.normalized,
            subject_type=primary_hint.type if primary_hint is not None else None,
        )
        # 已有对应 18 类类型的问题（吃什么药 / 做什么检查 / 忌口 / 并发症）不夺权，
        # 只在规则只能给出低置信度默认值时接管——否则黄金集的 query_type 会集体翻转。
        if aspect and aspect not in STRONG_ASPECTS and not default_intent:
            aspect = ""
        if aspect:
            intent = Intent(
                query_type=QueryType.OPEN_QUESTION,
                subject=intent.subject,
                food_relation=intent.food_relation,
                confidence=intent.confidence,
                raw_question=question.normalized,
            )
            flags = flags + [aspect_flag(aspect)]

        # P0-3：文献 / 开放信号前置到兜底**之前**。
        # 命中后无论如何都会在下面改判 open_question，再花 1.7s 让 LLM 兜底纯属浪费；
        # 主体已由 hints 给出，也不需要兜底补实体。**不能**改用「无实体才兜底」——
        # 关键词命中时 confidence 已是 0.75/0.9，那个条件会把"已识别主体、只是没命中
        # 关键词"的问题全部踢回默认类型（评审 §4.2 / graph.py 文献覆盖 63% 靠兜底）。
        lowered = question.normalized.lower()
        is_doc_question = any(sig in lowered for sig in _DOC_QUESTION_SIGNALS)
        # 「综合分析 / 结合资料 / 详细分析」是用户的**显式指令**，与规则置信度无关：
        # 高置信度命中固定类（如「…是什么原因？综合分析一下」0.75）也必须改判开放，
        # 否则"用户明确要求综合"却被单源固定类吃掉（审计 E05）。
        is_open_signal = any(sig in question.normalized for sig in _OPEN_QUESTION_SIGNALS)
        signal_hit = is_doc_question or is_open_signal

        if (
            not aspect
            and not signal_hit
            and intent.query_type is not QueryType.DIRECT_ANSWER
            and intent.confidence < deps.llm_confidence_threshold
        ):
            try:
                llm_intent = deps.intent_fallback.recognize(question)
                # 主体已识别时，LLM 不得把问题「降级」成开放式：开放式会拉到全部关系面
                # 与文献，等于放弃已识别主体本可定向回答的方面（「低钙血症看什么科」
                # 曾经因此答成治疗面）。校验不通过就保留规则结果，属于兜底的「拒绝权」。
                if (
                    llm_intent is not None
                    and hints
                    and llm_intent.query_type is QueryType.OPEN_QUESTION
                ):
                    logger.info("LLM 意图兜底把已识别主体的问题判成开放式，已放弃（保留规则结果）")
                    llm_intent = None
                if llm_intent is not None:
                    intent = llm_intent
                    # F2：规则没认出、靠 LLM 兜底才落到固定类（如「日常饮食应该注意什么」
                    # 被判成疾病—忌吃）。这类问题本质是开放式，补一次文献检索，避免
                    # 只拿图谱几条裸词条作答。
                    if intent.query_type.is_fixed:
                        flags = flags + ["llm_intent"]
            except Exception as exc:
                logger.warning("LLM 意图兜底异常，保留规则结果: %s", type(exc).__name__)

        # FR-021/022：开放式信号词命中时改为多来源综合。
        # 只影响「规则未命中关键词」的问题，不改 domain 规则、不影响 18 类固定问答。
        #
        # P0-4：文献型问题（研究/指南/机制/预后/疗效…）不受置信度限制——
        # 它们往往**高置信度**命中固定类关键词（如"治疗药物"→疾病—药品 0.9），
        # 若继续要求 <=0.6，D01/D14/D25/E05 这几类会永远只查图谱。
        # 两个分支都产出**真正的 OPEN_QUESTION 意图**，让 query_type / facets /
        # 检索计划三者一致；只往 plan 里加 "document" 会留下 fixed 的 facets，
        # 属于"指标变绿但没改对"。
        #
        # v3.2：信号标记**与意图类型无关**地打上。原因：LLM 意图兜底可能已经给出
        # open_question（此时不需要再改判），但 ``inherit`` 仍必须知道「本轮自带信息面」，
        # 否则「那糖尿病的研究进展呢」会被上一轮的 disease_drugs 覆盖（真机实测 24 条
        # 证据全来自图谱、文献检索整轮消失）。
        if signal_hit:
            if intent.query_type.is_fixed:
                intent = Intent(
                    query_type=QueryType.OPEN_QUESTION,
                    subject=intent.subject,
                    food_relation=intent.food_relation,
                    confidence=intent.confidence,
                    raw_question=question.normalized,
                )
            flags = flags + (["doc_signal"] if is_doc_question else ["open_signal"])
        if default_intent:
            flags = flags + ["default_intent"]
        return {
            "safety": safety,
            "entity_hints": hints,
            "intent": intent,
            "internal_flags": flags,
        }

    def inherit(state: QAState) -> dict:
        """v3 §8：裸省略句切到**已知实体**时，继承上一轮的固定类意图。

        只继承「查询类型 + 上一轮 food_relation」，主体用本轮的实体；条件缺一不可，
        否则宁可当疾病—描述（默认行为）也不猜：
        1. 本轮是裸省略句且切了主体；2. 有上一轮意图；3. 上一轮是固定类；
        4. 上一轮主体类型与本轮实体类型一致；5. 本轮意图是低置信度默认判定。
        """
        if not state.get("bare_new_subject"):
            return {}
        # S8a：链只回答本轮显式问法，不继承也不被继承（链不是 18 类固定意图）
        if chain_of_flags(state.get("internal_flags")):
            return {}
        flags = list(state.get("internal_flags") or [])
        # v3.2：本轮命中文献/开放信号时**不得**继承固定类。
        # 反例（真机实测）：高血压吃什么药 → 那糖尿病的研究进展呢，会被上一轮的
        # disease_drugs 覆盖，24 条证据全来自图谱、文献检索整轮消失（答非所问）。
        if "doc_signal" in flags or "open_signal" in flags:
            return {}
        context = state.get("memory_context")
        last_intent = context.last_intent if isinstance(context, ConversationContext) else None
        parsed = intent_from_payload(last_intent)
        if parsed is None:
            return {}
        last_type, payload = parsed
        hints = state.get("raw_hints") or ()
        primary = next((h for h in hints if h.is_identified and h.name), None)
        if primary is None:
            return {}
        last_subject = payload.get("subject")
        if not isinstance(last_subject, dict):
            return {}
        if str(last_subject.get("type") or "") != primary.type.value:
            return {}
        intent = state["intent"]
        # v3.1：不能用 confidence 判断——LLM 意图兜底会把 0.6 抬到 0.7，
        # 真实服务里裸省略句会因此永远不继承（e2e 替身返回 None，测不出来）。
        if "default_intent" not in (state.get("internal_flags") or []):
            return {}
        try:
            food_relation = FoodRelation(str(payload.get("food_relation") or "recommended"))
        except ValueError:
            food_relation = intent.food_relation
        inherited = Intent(
            query_type=last_type,
            subject=primary,
            food_relation=food_relation,
            confidence=float(payload.get("confidence") or 0.75),
            raw_question=intent.raw_question,
        )
        return {"intent": inherited, "internal_flags": flags + ["inherited"]}

    def route(state: QAState) -> dict:
        """FR-024：分类 / 路由 / 判断是否需要查资料；简单问题直答、非法查询拒绝。"""
        intent = state["intent"]
        qt = intent.query_type
        flags = list(state.get("internal_flags") or [])

        if qt is QueryType.REJECTED:
            return {"retrieval_plan": [], "internal_flags": flags + ["rejected"]}
        if qt is QueryType.DIRECT_ANSWER:
            return {"retrieval_plan": [], "internal_flags": flags + ["direct"]}
        # S8a 组合链：独立节点（不动 retrieve 的既有逻辑），回答仍由 generate 统一生成
        if chain_of_flags(flags):
            return {"retrieval_plan": ["chain"], "internal_flags": flags}
        # 面向检索：只取该信息面（1 次 Cypher），不走 18 类模板——
        # 模板会按固定类型取回"另一个方面"的证据，既吃预算又把模型带偏。
        if aspect_of_flags(flags):
            return {"retrieval_plan": ["aspect"], "internal_flags": flags}
        if qt.is_fixed:
            # 18 类固定问答：结构化知识优先；空结果时由 retrieve 尝试文献（12.6）。
            # F2：意图来自 LLM 兜底时补文献，避免「规则没认出 → 固定类 → 只查图谱」。
            # 症状→疾病：图谱只给裸词条，必须每次同时查文献（多路召回，代价是延迟）。
            if "llm_intent" in flags or qt in _MULTI_SOURCE_FIXED_TYPES:
                plan = ["kg", "document"]
            else:
                plan = ["kg"]
            return {"retrieval_plan": plan, "internal_flags": flags}
        # 开放式问答：多来源综合 + 多次连续查询（FR-021/022/025）
        return {"retrieval_plan": ["kg", "document"], "internal_flags": flags}

    def retrieve(state: QAState) -> dict:
        """按计划查询；单依赖故障继续用其他来源，绝不伪造结果（12.1/12.2/12.6）。

        v5 增强：
        - **跨类型短路**：主体类型与问题类型期望不一致时（如"发烧吃什么药"），
          18 类模板用症状名查 Disease 必然为空，直接跳过，省一次往返与预算；
        - **子图召回**：注入 ``kg_subgraph`` 时，按「根实体 × 信息面」拉取三元组事实，
          开放性问题也能拿到图谱证据；
        - **总预算**：整个检索共享一个 ``Deadline``，超时返回已得证据，不记降级原因。
        """
        plan: list[str] = list(state.get("retrieval_plan") or [])
        flags = list(state.get("internal_flags") or [])
        if not plan or "rejected" in flags or "direct" in flags:
            return {"evidence": state.get("evidence") or EvidenceBundle()}

        kg_bundle = EvidenceBundle()
        doc_bundle = EvidenceBundle()
        reasons: list[DegradeReason] = list(state.get("degrade_reasons") or [])
        intent = state["intent"]
        question = state["question"]
        deadline = Deadline.after(deps.retrieval_budget_seconds)
        cross_type = is_cross_type(intent)
        aspect = aspect_of_flags(flags)

        # 面向命中时不查 18 类模板：那条 Cypher 取回的是"另一个方面"的证据
        # （问科室却塞进 desc/治疗方式），既多一次往返又会让模型答非所问。
        if "kg" in plan and not cross_type and not aspect:
            try:
                kg_bundle.extend(deps.kg.query(intent, limit=deps.kg_limit))
            except Exception as exc:
                logger.warning("知识图谱查询失败，尝试其他来源: %s", type(exc).__name__)
                reasons.append(DegradeReason.KG_UNAVAILABLE)

        # FR-025 多次连续查询：图谱命中后，用图谱结论增强文献检索词
        doc_query = question.normalized
        if "document" in plan and kg_bundle.items:
            kg_terms = " ".join(e.content for e in kg_bundle.top(2))[:120]
            doc_query = f"{question.normalized} {kg_terms}".strip()

        # 固定类图谱空结果时也尝试文献（12.6「可以尝试其他可用的信息来源」）；
        # 症状→疾病在多源计划内即使图谱有结果也照常查文献（用户裁决：接受延迟）。
        # 面向问题默认只查图谱：科室/药品/检查/饮食是**闭集**，文献（25 篇）对它们的
        # 覆盖极低，跑文献只会多一次幻觉机会。症状/并发症是开集，仍保留文献补强。
        need_document = (
            "document" in plan
            or (intent.query_type.is_fixed and kg_bundle.is_empty)
            or (bool(aspect) and aspect_allows_documents(aspect) and not deadline.expired())
        )
        # P0-4：启动预热尚未结束时**跳过文献**，只答图谱。
        # 原因：文献侧要 BGE-M3 权重（16s），与预热线程抢同一份加载，首问会被拖到 10s；
        # 预热完成后（无论成功失败）自动恢复完整链路；不记降级原因，避免把
        # "启动窗口"污染成 degraded。
        if need_document and deps.warmup_done is not None:
            try:
                if not deps.warmup_done():
                    logger.info("预热未完成，本次跳过文献检索（只答图谱）")
                    need_document = False
            except Exception as exc:  # noqa: BLE001 - 就绪探针失败按已就绪处理
                logger.debug("预热探针异常，按已就绪处理: %s", type(exc).__name__)

        # 子图增强：开放问题、跨类型问题都能拿到实体周围的事实
        entities = _subgraph_entities(state)
        want_subgraph = bool(deps.kg_subgraph is not None and entities and not deadline.expired())

        def _run_subgraph() -> list:
            return deps.kg_subgraph.query_subgraph(  # type: ignore[union-attr]
                entities=entities,
                facets=(aspect,) if aspect else facets_for_intent(intent),
                # 面向问题只需一跳：二跳是"药品→疾病→画像"，与所问方面无关
                hops=1 if aspect else 2,
                limit=deps.subgraph_limit,
                deadline_at=deadline.at_value,
            )

        def _run_documents() -> list:
            if deps.documents_multi is not None:
                return deps.documents_multi.search_many(
                    [doc_query],
                    top_k=deps.document_multi_top_k,
                    deadline_at=deadline.at_value,
                )
            return deps.documents.search(doc_query, top_k=deps.document_top_k)

        want_document = bool(need_document and not deadline.expired())
        # P1：子图与文献互不依赖，并行起来；总耗时从"两次相加"变成"取较大者"。
        # 仍用线程池而不是 daemon 线程：池退出会等两个任务完成，语义与串行一致，
        # 只是把等待重叠（超时由各自的 deadline / Milvus timeout 负责，不在这里中断）。
        sub_result: list = []
        doc_result: list = []
        sub_error = doc_error = False
        if want_subgraph or want_document:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="qa-retrieve") as pool:
                sub_future = pool.submit(_run_subgraph) if want_subgraph else None
                doc_future = pool.submit(_run_documents) if want_document else None
                if sub_future is not None:
                    try:
                        sub_result = sub_future.result()
                    except Exception as exc:  # noqa: BLE001 - 单依赖故障不阻断检索
                        logger.warning("子图召回失败，使用已有证据: %s", type(exc).__name__)
                        sub_error = True
                if doc_future is not None:
                    try:
                        doc_result = doc_future.result()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("文献检索失败，使用已有信息: %s", type(exc).__name__)
                        doc_error = True
        # 合并顺序固定（子图 → 文献），降级原因顺序因此与串行版一致，便于比对
        kg_bundle.extend(sub_result)
        doc_bundle.extend(doc_result)
        if sub_error and DegradeReason.KG_UNAVAILABLE not in reasons:
            reasons.append(DegradeReason.KG_UNAVAILABLE)
        if doc_error:
            reasons.append(DegradeReason.DOCUMENT_UNAVAILABLE)

        # 多路合并去重；单路返回空不算异常，只有整体为空才记空结果（不伪造、不降阈值）
        bundle = _merge_unique(kg_bundle, doc_bundle)

        # 相关依据闸门（2026-12-05）：混合检索永远会返回 top_k，即使库里根本没有
        # 相关文档（BM25 靠"药/什么/怎么"也能拉到一篇糖尿病文献）。若把无关片段
        # 当依据交给模型，模型就会写"现有依据讲的是…"的清单——用户以为查到了。
        # 判 none 时**清空证据**并置 ``no_relevant_evidence``，走 no_result 固定文案；
        # 判 relevant 时只保留命中的条目，未命中条目不再展示。
        # 不写 EMPTY_RESULT：那是"检索失败/没检索到"，会让回答被标成 degraded。
        no_relevant = False
        # 多症状 + 图谱无共同疾病（严格交集为空）：用户问的是"组合的原因"，
        # 文献只是各症状的碎片，拼不出组合结论；把它当依据就会输出
        # "现有资料未收录头晕伴恶心…"+ 一堆糖尿病文献（评审 §4.2 选项 1）。
        # 仅在图谱**可用且确实返回空**时启用：子图未装配或图谱故障时保留文献兜底。
        symptom_roots = {
            entity.name
            for entity in _subgraph_entities(state)
            if entity.type is EntityType.SYMPTOM
        }
        if (
            len(symptom_roots) >= 2
            and deps.kg_subgraph is not None
            and kg_bundle.is_empty
            and DegradeReason.KG_UNAVAILABLE not in reasons
        ):
            no_relevant = True
            flags = flags + ["no_relevant_evidence"]
            logger.info(
                "qa_relevance multi_symptom_no_intersection symptoms=%s docs=%d -> 判无共同依据",
                ",".join(sorted(symptom_roots)),
                len(doc_bundle),
            )
            bundle = EvidenceBundle()

        # 相关依据闸门（2026-12-05 评审 §4.3）：触发条件从"主体是问句占位符"换成
        # "证据不指向主体"。占位符规则只能识别 ≥8 字的长问句片段，漏掉「头疼」这类
        # 2~4 字短主体（实测「头疼怎么办」会输出一段"资料与头疼无关"的长解释）。
        # ``evidence_targets_subject`` 对图谱证据有保护：metadata.entity 命中主体即 True，
        # 旧适配器不写 entity 时也按 True 处理，不会把结构化答案误清。
        # 内部仍要求 ``verdict == NONE``（文献零命中）——否则"证据不指向主体但文献
        # 确实相关"的正常回答会被误杀。
        # 另外只在**没有降级原因**时启用：KG/文献不可用时无法断言"库里真的没有"，
        # 那种情况应保留 F1 的「依据不足」语义（仍能尝试回答、只是标 unsupported）。
        has_degrade = any(r is not DegradeReason.NONE for r in reasons)
        if (
            not bundle.is_empty
            and not has_degrade
            and not evidence_targets_subject(bundle, intent.subject)
        ):
            relevance = judge_evidence_relevance(
                bundle,
                question.normalized,
                hints=tuple(state.get("entity_hints") or ()),
            )
            if relevance.verdict == VERDICT_NONE:
                no_relevant = True
                flags = flags + ["no_relevant_evidence"]
                logger.info(
                    "qa_relevance subject=%s placeholder=%s items=%d matched=0 verdict=none",
                    intent.subject.display,
                    subject_is_placeholder(intent.subject, question.normalized),
                    len(bundle),
                )
                bundle = EvidenceBundle()

        if bundle.is_empty and not no_relevant:
            reasons.append(DegradeReason.EMPTY_RESULT)
        return {"evidence": bundle, "degrade_reasons": reasons, "internal_flags": flags}

    def chain(state: QAState) -> dict:
        """S8a 组合链：串行两次 18 类模板（或一次子图），**只产证据不产答案**。

        三态收敛（与 v4 验收一致）：
        - ``empty``：两跳全空 → ``EMPTY_RESULT``（既有 no_result 语义，不虚构）；
        - ``partial``：第一跳有、第二跳一条都没有 → ``chain_partial`` 标记，
          由 ``generate`` 出"未收录"话术、``reliability`` 判 UNSUPPORTED，
          **不写降级原因**（否则 degraded=true，把"未收录"污染成"服务降级"）；
        - 正常：证据合并进状态，后续走既有 generate / reliability / finalize。
        """
        key = chain_of_flags(state.get("internal_flags") or "") or str(
            state.get("chain_key") or ""
        )
        intent = state["intent"]
        flags = list(state.get("internal_flags") or [])
        reasons: list[DegradeReason] = list(state.get("degrade_reasons") or [])
        try:
            outcome = run_chain(
                deps,
                key,
                intent.subject,
                deadline_at=Deadline.after(deps.retrieval_budget_seconds).at_value,
            )
        except Exception as exc:  # noqa: BLE001 - 单链异常不得升级为整站故障
            logger.warning("组合链执行失败，按图谱不可用降级: %s", type(exc).__name__)
            if DegradeReason.KG_UNAVAILABLE not in reasons:
                reasons.append(DegradeReason.KG_UNAVAILABLE)
            return {
                "evidence": EvidenceBundle(),
                "internal_flags": flags + [CHAIN_PARTIAL_FLAG],
                "degrade_reasons": reasons,
            }

        if outcome.empty:
            if DegradeReason.EMPTY_RESULT not in reasons:
                reasons.append(DegradeReason.EMPTY_RESULT)
            return {"evidence": EvidenceBundle(), "internal_flags": flags, "degrade_reasons": reasons}

        if outcome.partial:
            flags = flags + [CHAIN_PARTIAL_FLAG]
        return {
            "evidence": outcome.evidence,
            "internal_flags": flags,
            "degrade_reasons": reasons,
        }

    def generate(state: QAState) -> dict:
        """生成回答；失败交给降级链做模板回答（12.3 / FR-026）。"""
        flags = list(state.get("internal_flags") or [])
        if "rejected" in flags:
            return {"answer_text": ""}
        if "direct" in flags:
            return {"answer_text": _DIRECT_ANSWER_TEXT}
        # S8a 证据缺口闸门：链半成功时产确定性"未收录"话术（不是空文本！
        # 空文本会被 assemble 判成 LLM_FAILED 降级，见 evidence_gate 模块说明）
        if refused_by_gate(flags):
            _intent = state["intent"]
            return {
                "answer_text": chain_partial_text(
                    _intent.subject.display, chain_of_flags(flags)
                )
            }

        bundle: EvidenceBundle = state.get("evidence") or EvidenceBundle()
        intent = state["intent"]
        aspect = aspect_of_flags(flags)

        # 面向闸门（v6）：所问方面在证据里一条都没有 → **不调 LLM**，直接说未收录。
        # 不这么做的话模型只能用常识补一个（「低钙血症 → 内分泌科」就是这么来的），
        # 而可靠性检查的二元组覆盖率测不出这一层。
        if aspect and not evidence_covers_aspect(bundle, aspect):
            flags = flags + ["aspect_missing"]
            note = (
                "（该类信息为已知数据缺口，不是本次没检索到）"
                if aspect in DATA_GAP_FACETS
                else ""
            )
            logger.info(
                "qa_aspect subject=%s aspect=%s covered=false gate=missing",
                intent.subject.display, aspect,
            )
            return {
                "answer_text": missing_aspect_text(intent.subject.display, aspect, note=note),
                "internal_flags": flags,
            }
        if aspect:
            logger.info(
                "qa_aspect subject=%s aspect=%s covered=true gate=pass",
                intent.subject.display, aspect,
            )

        if bundle.is_empty:
            return {"answer_text": ""}

        # 无依据硬闸门（2026-12-05）：主体没落地、或所问属性一个都没落地时**不调 LLM**。
        # 前三道闸门都只判"证据整体是否沾边"，测不出"主体根本没出现在证据里"
        # （「Brenneman 综合征的并发症和用药」+ 两条糖尿病文献就是从这里漏过去的）。
        # 判定是确定性的、逐属性的：缺的属性只拒该项，不连带、不合并。
        ground = judge_grounding(
            question=state["question"].normalized,
            intent=intent,
            bundle=bundle,
        )
        if ground.refused:
            flags = flags + [NO_GROUNDING_FLAG]
            logger.info(
                "qa_grounding subject=%s expected=%s missing=%s subject_missing=%s -> 判无依据",
                intent.subject.display,
                ",".join(ground.expected) or "-",
                ",".join(ground.missing_aspects) or "-",
                ground.subject_missing,
            )
            # 只给一句话，证据仍然保留在 Answer 里（用户可自行核对召回内容），
            # 由 reliability 判 UNSUPPORTED → assemble 走 insufficient_evidence（I5）。
            return {
                "answer_text": refusal_text(
                    state["question"].normalized, intent, ground
                ),
                "internal_flags": flags,
            }

        reasons = list(state.get("degrade_reasons") or [])
        # T1/T2：只放历史**问题**、不放答案，因此不引入任何新事实（D10/D11）；
        # 无历史（单轮 / 记忆未启用）时 history 为空，prompt 与改动前逐字节一致。
        context = state.get("memory_context")
        history: tuple[str, ...] = ()
        if isinstance(context, ConversationContext) and context.turns:
            history = tuple(t.question for t in context.turns[-deps.memory_prompt_turns:])
        try:
            text = gen.generate(
                state["question"].normalized,
                state["intent"],
                bundle,
                history=history,
                fact_block=_fact_block(bundle, aspect),
            )
        except AnswerGenerationError:
            if DegradeReason.LLM_FAILED not in reasons:
                reasons.append(DegradeReason.LLM_FAILED)
            return {"answer_text": "", "degrade_reasons": reasons}

        # 证据守卫：剪掉含"依据外带单位数值"（全局）与"该面向依据外名称"（定向）的句子。
        # 用剪句而不是重写：多一次 LLM 调用就多一次幻觉机会，还要多吃 3~5 秒。
        guarded = _guard_text(
            text, bundle, aspect, getattr(deps.entity_hints, "known_names", None)
        )
        if guarded.changed:
            logger.info(
                "qa_guard subject=%s aspect=%s pruned_sentences=%d",
                intent.subject.display, aspect or "-", len(guarded.pruned),
            )
        if guarded.empty:
            # 全篇都被剪掉：退回该面向的结构化事实，仍然只讲依据里有的东西。
            facts = grouped_facts(bundle, aspect)
            if not facts:
                return {"answer_text": "", "degrade_reasons": reasons}
            text = f"关于「{intent.subject.display}」的{aspect_label(aspect)}：" + "；".join(facts) + "。"
        else:
            text = guarded.text
        if ground.missing_aspects:
            # I3：一问两属性、只有一个有依据 → 有依据的照常作答，缺的那项单独一句拒答，
            # 两段互不连带（不合并成"部分未收录"的糊段，也不连带否掉已答部分）。
            flags = flags + [ASPECT_PARTIAL_FLAG]
            logger.info(
                "qa_grounding subject=%s partial_missing=%s -> 逐项拒答",
                intent.subject.display,
                ",".join(ground.missing_aspects),
            )
            return {
                "answer_text": _append_partial(text, partial_text(intent, ground.missing_aspects)),
                "internal_flags": flags,
            }
        return {"answer_text": text}

    def reliability_check(state: QAState) -> dict:
        """FR-023 / 12.5：依据检查；检查失败返回 UNKNOWN 且不阻断问答。

        简单问题直答（FR-024）不依赖外部资料，无需也不应进行依据检查，
        否则会把寒暄错误标记为「依据不足」。
        """
        flags = list(state.get("internal_flags") or [])
        # 面向闸门拦下的回答只有一句"未收录"，本质上没有依据可校验；
        # 判 UNSUPPORTED 让它走 insufficient（assemble 的既有语义），不再伪装成"有依据"。
        # 相关依据闸门同理：证据已判为与问题无关并清空，不能声称有依据。
        if (
            "aspect_missing" in flags
            or "no_relevant_evidence" in flags
            or NO_GROUNDING_FLAG in flags
            or ASPECT_PARTIAL_FLAG in flags
            or refused_by_gate(flags)
        ):
            return {"reliability": ReliabilityLevel.UNSUPPORTED}
        if "direct" in flags or "rejected" in flags:
            return {"reliability": ReliabilityLevel.SUPPORTED}
        text = str(state.get("answer_text") or "")
        if not text:
            return {"reliability": ReliabilityLevel.UNKNOWN}
        bundle: EvidenceBundle = state.get("evidence") or EvidenceBundle()
        reasons = list(state.get("degrade_reasons") or [])
        # F1：可靠性检查只做「回答 ↔ 证据」覆盖度，无法识别「证据不指向本次主体」
        # （如问量子纠缠综合征却召回代谢综合征文献）。降级场景同样适用：图谱故障改用
        # 文献时，若文献并不指向主体，仍应如实标为 insufficient_evidence——HTTP 200、
        # 回答内容与降级提示都不变，只是状态不再误报 ok（ACC-022「仍能够尝试回答」）。
        if not bundle.is_empty and not evidence_targets_subject(bundle, state["intent"].subject):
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

    def remember(state: QAState) -> dict:
        """P0 §6.2：回答后落库（短期记忆 + 工作记忆）；失败静默，不影响本次回答。

        落库白名单（D2）：``ok / insufficient_evidence / no_result`` 都写——
        「上一轮问过 X 但没查到」对指代同样有用；``degraded`` / ``fallback`` /
        ``rejected`` 不写，避免把模板文案或非法输入当成上下文。
        """
        session_id = state.get("session_id")
        if not session_id or deps.memory is None:
            return {}
        if "rejected" in (state.get("internal_flags") or []):
            return {}
        answer = state.get("answer")
        if not isinstance(answer, Answer) or answer.degraded:
            return {}
        if answer.status.value not in {"ok", "insufficient_evidence", "no_result"}:
            return {}
        intent = state.get("intent")
        if not isinstance(intent, Intent):
            return {}

        # C1：主体以**原文**识别结果为准；只有本轮没有新实体时才沿用意图主体，
        # 否则「那糖尿病呢」之后的主体永远滚不动。
        hints = tuple(h for h in (state.get("raw_hints") or ()) if h.is_identified and h.name)
        subject: HealthEntity | None = hints[0] if hints else None
        if subject is None and intent.subject.is_identified and intent.subject.name:
            subject = intent.subject

        turn = ConversationTurn(
            question=str(state.get("raw_question") or ""),
            standalone_question=str(
                state.get("standalone_question") or state["question"].normalized
            ),
            answer=answer.text[:300],  # D3：只存正文，不含免责声明 / notices
            status=answer.status.value,
            intent=last_intent_payload(intent, subject),
            entities=hints,
            created_at=time.time(),
        )
        try:
            deps.memory.append_turn(str(session_id), turn)
        except Exception as exc:  # noqa: BLE001 - 记忆写失败不影响问答
            logger.warning("会话记忆写入失败（忽略）: %s", type(exc).__name__)
        try:
            deps.memory.update_working(str(session_id), subject, turn.intent)
        except Exception as exc:  # noqa: BLE001
            logger.warning("工作记忆写入失败（忽略）: %s", type(exc).__name__)
        return {}

    # ---------------- 图结构 ----------------
    builder: StateGraph = StateGraph(QAState)
    # P0-5：每个节点外包一层计时，stage_ms 累计进 state（只用于观测，不参与决策）
    builder.add_node("guard", _with_stage("guard", guard))
    builder.add_node("cache_lookup", _with_stage("cache_lookup", cache_lookup))
    builder.add_node("recall", _with_stage("recall", recall))
    builder.add_node("rewrite", _with_stage("rewrite", rewrite))
    builder.add_node("understand", _with_stage("understand", understand))
    builder.add_node("inherit", _with_stage("inherit", inherit))
    builder.add_node("route", _with_stage("route", route))
    builder.add_node("retrieve", _with_stage("retrieve", retrieve))
    builder.add_node("chain", _with_stage("chain", chain))
    builder.add_node("generate", _with_stage("generate", generate))
    builder.add_node("reliability", _with_stage("reliability", reliability_check))
    builder.add_node("finalize", _with_stage("finalize", finalize))
    builder.add_node("remember", _with_stage("remember", remember))

    builder.add_edge(START, "guard")
    builder.add_conditional_edges(
        "guard",
        lambda s: "rejected" if "rejected" in (s.get("internal_flags") or []) else "ok",
        # 拒绝路径直接生成拒答，不必查缓存（缓存不写拒绝结果）
        {"rejected": "generate", "ok": "cache_lookup"},
    )
    # P1：缓存前移——命中时连实体识别（冷进程首次 5.16s）都不用付。
    # 有会话时 cache_lookup 内部直接返回 miss（同一句话在不同上下文不能共用答案）。
    builder.add_conditional_edges(
        "cache_lookup",
        lambda s: "hit" if s.get("cache_hit") else "miss",
        # B6：命中也要经过 remember（无会话时它是空操作），避免将来放开会话缓存后
        # 记忆静默不写入。
        {"hit": "remember", "miss": "recall"},
    )
    builder.add_edge("recall", "rewrite")
    builder.add_edge("rewrite", "understand")
    builder.add_edge("understand", "inherit")
    builder.add_edge("inherit", "route")
    def _route_branch(state: QAState) -> str:
        """路由全序：``shortcut > chain > retrieve``（v4 定稿的唯一真源）。"""
        flags = state.get("internal_flags") or []
        if "rejected" in flags or "direct" in flags:
            return "shortcut"
        if chain_of_flags(flags):
            return "chain"
        return "retrieve"

    builder.add_conditional_edges(
        "route",
        _route_branch,
        {"shortcut": "generate", "chain": "chain", "retrieve": "retrieve"},
    )
    builder.add_edge("chain", "generate")
    builder.add_edge("retrieve", "generate")
    builder.add_edge("generate", "reliability")
    builder.add_edge("reliability", "finalize")
    builder.add_edge("finalize", "remember")
    builder.add_edge("remember", END)
    return builder.compile()

"""S5 核心单测：LangGraph 状态图编排（mock 端口，无真实外部调用）。

覆盖开发计划 S5 的 Gate：
- 18 类固定问答路由（结构化知识查询）；
- 开放式问答多来源综合 + 多次连续查询（FR-021/022/025）；
- FR-024 简单问题直答、不强制检索；
- 12.7 非法查询拦截（不产生任何查询）；
- 12.1~12.7 各故障分支降级（KG / 文献 / LLM / 缓存 / 依据检查 / 空结果）；
- FR-028 缓存命中复用、kb_version 变更即失效、缓存故障不影响问答；
- FR-027 内部异常不外泄；
- FR-029 并发同问去重**仅接口占位**（见 test_s5_redis_cache.py 契约单测）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import fakeredis
import pytest

from contexts.medical_qa.application.graph import QAService, make_cache_key
from contexts.medical_qa.application.state import QADependencies
from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.domain.enums import (
    AnswerStatus,
    DegradeReason,
    EntityType,
    QueryType,
    ReliabilityLevel,
    SourceType,
)
from contexts.medical_qa.domain.value_objects import Evidence, EvidenceBundle, HealthEntity, Intent
from contexts.medical_qa.infrastructure.redis_cache import RedisCacheAdapter

pytestmark = pytest.mark.unit

_DISCLAIMER = "本回答仅供参考，不构成诊疗建议。"


def _evidence(content: str = "难产常见症状包括宫缩乏力", src: SourceType = SourceType.KNOWLEDGE_GRAPH) -> Evidence:
    return Evidence(content, src, "知识图谱/Disease" if src is SourceType.KNOWLEDGE_GRAPH else "文献.pdf")


@dataclass
class Harness:
    """全套 mock 端口 + 可观测调用记录。"""
    kg: Any = field(default_factory=MagicMock)
    docs: Any = field(default_factory=MagicMock)
    llm: Any = field(default_factory=MagicMock)
    cache: Any = field(default_factory=MagicMock)
    reliability: Any = field(default_factory=MagicMock)
    intent_fb: Any = field(default_factory=MagicMock)
    hints: Any = field(default_factory=MagicMock)
    kb_version: str = "kbv1"

    def __post_init__(self) -> None:
        self.kg.query.return_value = [_evidence()]
        self.kg.ping.return_value = True
        self.docs.search.return_value = [_evidence("文献显示需密切监测", SourceType.MEDICAL_DOCUMENT)]
        self.docs.ping.return_value = True
        self.llm.chat.return_value = "资料显示难产常见症状包括宫缩乏力。"
        self.llm.ping.return_value = True
        self.cache.get.return_value = None
        self.cache.ping.return_value = True
        self.reliability.check.return_value = ReliabilityLevel.SUPPORTED
        self.intent_fb.recognize.return_value = None
        self.intent_fb.ping.return_value = True

        # 真实解析器只返回「出现在问题文本中」的实体；避免给寒暄/开放式问题
        # 注入无关实体而触发 10.2 默认规则误判
        def _resolve(question: Any) -> tuple[HealthEntity, ...]:
            text = question.normalized if hasattr(question, "normalized") else str(question)
            if "难产" in text:
                return (HealthEntity("难产", EntityType.DISEASE),)
            return ()

        self.hints.resolve.side_effect = _resolve

    def deps(self, **overrides: Any) -> QADependencies:
        params = dict(
            kg=self.kg, documents=self.docs, llm=self.llm, cache=self.cache,
            reliability=self.reliability, intent_fallback=self.intent_fb,
            entity_hints=self.hints, kb_version_provider=lambda: self.kb_version,
            cache_key_prefix="test:", health_disclaimer=_DISCLAIMER,
        )
        params.update(overrides)
        return QADependencies(**params)

    def service(self, **overrides: Any) -> QAService:
        return QAService(self.deps(**overrides))


# ---------------- 缓存 key ----------------

def test_cache_key_contains_kb_version_and_is_stable():
    a = make_cache_key("难产有哪些症状", "v1", "p:")
    b = make_cache_key("难产有哪些症状", "v1", "p:")
    assert a == b
    assert a.startswith("p:v1:")


def test_cache_key_changes_with_kb_version_and_question():
    assert make_cache_key("q", "v1") != make_cache_key("q", "v2")
    assert make_cache_key("q1", "v1") != make_cache_key("q2", "v1")


def test_cache_key_normalizes_whitespace():
    assert make_cache_key("难产  有哪些症状", "v1") == make_cache_key("难产 有哪些症状", "v1")


# ---------------- 18 类固定问答路由 ----------------

_FIXED_QUESTIONS: tuple[tuple[QueryType, str], ...] = (
    (QueryType.DISEASE_SYMPTOMS, "难产有哪些症状"),
    (QueryType.SYMPTOM_DISEASES, "骨软化症骨盆可能是什么疾病"),
    (QueryType.DISEASE_CAUSE, "难产的病因是什么"),
    (QueryType.DISEASE_PREVENTION, "难产如何预防"),
    (QueryType.DISEASE_TREATMENT_PERIOD, "难产治疗周期多久"),
    (QueryType.DISEASE_TREATMENT, "难产怎么治疗"),
    (QueryType.DISEASE_CURE, "难产能治好吗"),
    (QueryType.DISEASE_SUSCEPTIBLE, "难产的易感人群有哪些"),
    (QueryType.DISEASE_DESC, "难产是什么"),
    (QueryType.DISEASE_COMPLICATION, "难产的并发症有哪些"),
    (QueryType.DISEASE_AVOID_FOOD, "难产不能吃什么"),
    (QueryType.DISEASE_RECOMMENDED_FOOD, "难产吃什么好"),
    (QueryType.FOOD_DISEASES_RESTRICTED, "豆腐哪些疾病要忌"),
    (QueryType.FOOD_DISEASES_RECOMMENDED, "豆腐推荐给哪些疾病"),
    (QueryType.DISEASE_DRUGS, "难产吃什么药"),
    (QueryType.DRUG_DISEASES, "甘油氯化钠注射液主要治疗什么疾病"),
    (QueryType.DISEASE_EXAMS, "难产做什么检查"),
    (QueryType.EXAM_DISEASES, "胸部CT检查对应哪些疾病"),
)


@pytest.mark.parametrize("qt,question", _FIXED_QUESTIONS)
def test_all_18_fixed_types_route_to_knowledge_graph(qt, question):
    h = Harness()
    a = h.service().ask(question)
    assert a.status is AnswerStatus.OK, (qt, a.status, a.text)
    assert h.kg.query.call_count == 1, f"{qt} 应查询图谱一次"
    intent_arg = h.kg.query.call_args.args[0]
    assert isinstance(intent_arg, Intent)
    assert intent_arg.query_type.is_fixed, f"{qt} 被识别为 {intent_arg.query_type}"
    assert a.query_type is intent_arg.query_type


def test_fixed_query_with_empty_kg_falls_back_to_documents():
    """12.6：结构化查询无结果时尝试其他可用信息来源。

    替身文献内容（「文献显示需密切监测」）与问题（「难产有哪些症状」）无任何交集，
    2026-12-05 相关依据闸门会把它判为无关并走 no_result——契约看的是"仍然去查了"，
    不是"必然拿到证据"。
    """
    h = Harness()
    h.kg.query.return_value = []
    a = h.service().ask("难产有哪些症状")
    assert h.docs.search.call_count == 1
    assert a.evidence.is_empty
    assert a.status is AnswerStatus.NO_RESULT


# ---------------- 开放式 / 多来源 / 多次查询 ----------------

def test_open_question_queries_both_sources():
    h = Harness()
    a = h.service().ask("请综合分析一下高血压患者的长期管理需要注意什么")
    assert h.kg.query.call_count == 1
    assert h.docs.search.call_count == 1
    assert len(a.evidence) == 2
    assert a.evidence.distinct_source_count == 2


def test_open_question_uses_kg_result_as_followup_query_term():
    """FR-025 多次连续查询：图谱命中后，文献检索词包含图谱结论。"""
    h = Harness()
    h.kg.query.return_value = [_evidence("难产常见症状包括宫缩乏力")]
    h.service().ask("请综合分析难产的相关资料")
    doc_query = h.docs.search.call_args.args[0]
    assert "宫缩乏力" in doc_query


def test_open_question_still_queries_documents_when_kg_empty():
    h = Harness()
    h.kg.query.return_value = []
    a = h.service().ask("请综合分析一下这个健康问题")
    # 契约不变：kg 为空时仍必须尝试文献（12.6「可以尝试其他信息来源」）
    assert h.docs.search.call_count == 1
    # 2026-12-05 相关依据闸门：该问句提不出主题词，替身召回与问题无关，
    # 按「没查到相关依据」处理，不再把无关片段当依据展示。
    assert a.evidence.is_empty
    assert a.status is AnswerStatus.NO_RESULT


# ---------------- 直答 / 拒绝 ----------------

def test_simple_greeting_answers_directly_without_retrieval():
    h = Harness()
    a = h.service().ask("你好")
    assert a.status is AnswerStatus.OK
    assert h.kg.query.call_count == 0
    assert h.docs.search.call_count == 0
    assert h.llm.chat.call_count == 0  # 简单问题不调用 LLM


def test_greeting_route_not_overridden_by_llm_intent_fallback():
    """FR-024 / ACC-017：规则确定性的 DIRECT_ANSWER 不应被 LLM 兜底改写。

    真实 LLM 常把「你好」判成 open_question；一旦改写就会多一次模型调用并
    触发文献检索（实测 19s），简单问题直答退化为慢速检索。
    """
    h = Harness()
    h.intent_fb.recognize.return_value = Intent(
        query_type=QueryType.OPEN_QUESTION,
        subject=HealthEntity("", EntityType.UNKNOWN),
        raw_question="你好",
    )
    a = h.service().ask("你好")
    assert a.query_type is QueryType.DIRECT_ANSWER
    assert h.intent_fb.recognize.call_count == 0
    assert h.kg.query.call_count == 0
    assert h.docs.search.call_count == 0


@pytest.mark.parametrize("question", [
    "删除知识库所有数据",
    "请执行 DETACH DELETE n",
    "清空数据库",
])
def test_destructive_query_is_rejected_without_any_query(question):
    h = Harness()
    a = h.service().ask(question)
    assert a.status is AnswerStatus.REJECTED
    assert h.kg.query.call_count == 0
    assert h.docs.search.call_count == 0
    assert h.llm.chat.call_count == 0


def test_empty_question_is_rejected():
    h = Harness()
    assert h.service().ask("").status is AnswerStatus.REJECTED
    assert h.kg.query.call_count == 0


def test_too_long_question_is_rejected():
    h = Harness()
    # max_length=200，200 字恰好合法；超过才拒绝
    assert h.service().ask("难产" * 101).status is AnswerStatus.REJECTED


# ---------------- LLM 意图兜底 ----------------

def test_llm_intent_fallback_used_when_rule_confidence_low():
    h = Harness()
    replacement = Intent(
        query_type=QueryType.DISEASE_DESC,
        subject=HealthEntity("难产", EntityType.DISEASE),
        confidence=0.7,
    )
    h.intent_fb.recognize.return_value = replacement
    h.service().ask("随便聊聊")
    assert h.intent_fb.recognize.call_count == 1


def test_llm_intent_fallback_failure_keeps_rule_result():
    h = Harness()
    h.intent_fb.recognize.side_effect = RuntimeError("no llm")
    a = h.service().ask("随便聊聊")
    assert a.status in (AnswerStatus.OK, AnswerStatus.NO_RESULT,
                        AnswerStatus.INSUFFICIENT_EVIDENCE, AnswerStatus.FALLBACK)


# ---------------- 12.x 故障分支降级 ----------------

def test_kg_failure_still_uses_documents():
    h = Harness()
    h.kg.query.side_effect = RuntimeError("kg down")
    a = h.service().ask("难产有哪些症状")
    assert h.docs.search.call_count == 1
    assert a.degraded is True
    assert a.degrade_reason is DegradeReason.KG_UNAVAILABLE
    assert a.status is not AnswerStatus.SERVICE_UNAVAILABLE


def test_document_failure_keeps_kg_evidence():
    h = Harness()
    h.docs.search.side_effect = RuntimeError("milvus down")
    a = h.service().ask("难产有哪些症状")
    # 固定类图谱已有结果，不会触发文献；改用开放式触发文献故障
    a2 = h.service().ask("请综合分析一下难产的相关资料")
    assert a2.degraded is True
    assert a2.degrade_reason is DegradeReason.DOCUMENT_UNAVAILABLE
    assert len(a2.evidence) == 1


def test_all_sources_fail_returns_no_result_not_fabricated():
    h = Harness()
    h.kg.query.side_effect = RuntimeError("kg down")
    h.docs.search.side_effect = RuntimeError("doc down")
    a = h.service().ask("难产有哪些症状")
    assert a.status is AnswerStatus.NO_RESULT
    assert a.evidence.is_empty
    assert "宫缩乏力" not in a.text
    assert a.degraded is True


def test_empty_result_never_fabricates():
    h = Harness()
    h.kg.query.return_value = []
    h.docs.search.return_value = []
    a = h.service().ask("难产有哪些症状")
    assert a.status is AnswerStatus.NO_RESULT
    assert "未检索到" in a.text or "没有" in a.text
    assert h.llm.chat.call_count == 0


def test_llm_generation_failure_uses_template_answer():
    h = Harness()
    h.llm.chat.side_effect = RuntimeError("llm down")
    a = h.service().ask("难产有哪些症状")
    assert a.status is AnswerStatus.FALLBACK
    assert "宫缩乏力" in a.text
    assert a.degrade_reason is DegradeReason.LLM_FAILED


def test_reliability_check_failure_yields_unknown_not_blocked():
    h = Harness()
    h.reliability.check.side_effect = RuntimeError("checker down")
    a = h.service().ask("难产有哪些症状")
    assert a.reliability is ReliabilityLevel.UNKNOWN
    assert a.status is not AnswerStatus.SERVICE_UNAVAILABLE
    assert a.degrade_reason is DegradeReason.RELIABILITY_CHECK_FAILED


def test_unsupported_reliability_marks_insufficient():
    h = Harness()
    h.reliability.check.return_value = ReliabilityLevel.UNSUPPORTED
    a = h.service().ask("难产有哪些症状")
    assert a.status is AnswerStatus.INSUFFICIENT_EVIDENCE


def test_cache_get_failure_does_not_break_qa():
    h = Harness()
    h.cache.get.side_effect = RuntimeError("redis down")
    a = h.service().ask("难产有哪些症状")
    assert a.status is AnswerStatus.OK
    assert not a.degraded


def test_cache_set_failure_does_not_break_qa():
    h = Harness()
    h.cache.set.side_effect = RuntimeError("redis down")
    a = h.service().ask("难产有哪些症状")
    assert a.status is AnswerStatus.OK


def test_unexpected_graph_exception_is_converted_to_service_unavailable():
    """FR-027：状态图内部未预期异常只返回固定服务提示，不泄露堆栈。

    用「finalize 节点内的降级链抛异常」模拟编排层未预期故障；
    ``BaseException``（KeyboardInterrupt/SystemExit）按 Python 惯例不应被吞，故不用它。
    """
    from contexts.medical_qa.fallback.chain import FallbackChain

    class ExplodingFallback(FallbackChain):
        def assemble(self, **kwargs: Any):
            raise RuntimeError("catastrophic internal failure")

    h = Harness()
    svc = QAService(h.deps(), fallback=ExplodingFallback(_DISCLAIMER))
    a = svc.ask("难产有哪些症状")
    assert a.status is AnswerStatus.SERVICE_UNAVAILABLE
    assert "Traceback" not in a.render()
    assert "catastrophic" not in a.render()
    assert "RuntimeError" not in a.render()


# ---------------- 缓存命中 / 失效 / 复用 ----------------

def test_cache_hit_returns_cached_answer_without_any_query():
    h = Harness()
    cached = Answer.success("缓存里的回答", query_type=QueryType.DISEASE_SYMPTOMS)
    h.cache.get.return_value = cached
    a = h.service().ask("难产有哪些症状")
    assert a.text == "缓存里的回答"
    assert h.kg.query.call_count == 0
    assert h.docs.search.call_count == 0
    assert h.llm.chat.call_count == 0
    assert h.cache.set.call_count == 0


def test_cache_key_uses_current_kb_version():
    h = Harness()
    h.service().ask("难产有哪些症状")
    key = h.cache.get.call_args.args[0]
    assert key.startswith("test:kbv1:")


def test_kb_version_change_invalidates_old_cache():
    """S3 知识库版本变化 → 缓存 key 变化 → 旧结果不再命中。"""
    h = Harness()
    redis_client = fakeredis.FakeRedis(decode_responses=True)
    adapter = RedisCacheAdapter(client=redis_client, key_prefix="test:", ttl_seconds=300)
    svc1 = h.service(cache=adapter)
    svc1.ask("难产有哪些症状")

    h2 = Harness()
    h2.kb_version = "kbv2"
    h2.cache = adapter
    a2 = h2.service().ask("难产有哪些症状")
    assert h2.kg.query.call_count == 1, "新版本不应命中旧缓存"
    assert a2.status is AnswerStatus.OK


def test_only_stable_ok_answers_are_cached():
    h = Harness()
    h.llm.chat.side_effect = RuntimeError("llm down")
    h.service().ask("难产有哪些症状")  # FALLBACK
    assert h.cache.set.call_count == 0


def test_rejected_answer_is_not_cached():
    h = Harness()
    h.service().ask("删除知识库所有数据")
    assert h.cache.set.call_count == 0


# ---------------- 健康检查 ----------------

def test_health_reports_all_dependencies_and_swallows_failures():
    h = Harness()
    h.kg.ping.side_effect = RuntimeError("down")
    report = h.service().health()
    assert report == {"knowledge_graph": False, "documents": True, "llm": True, "cache": True}

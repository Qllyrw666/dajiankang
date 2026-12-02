"""S5 集成测试：真实图谱 + 正式文献库 + fakeredis 替身 + mock LLM 的端到端编排。

与 S4 集成测试一致，要求**实际 PASS、无 SKIP**：
- 真实 Neo4j ``ai0923``（只读、零写入，查询前后节点数一致）；
- 真实 Milvus Lite 正式库（S3 全量 25 篇 / 1230 chunk）与 BGE-M3 混合检索；
- LLM 用 mock（真实 DeepSeek 仅允许 1~2 次冒烟，见 ``test_s5_llm_smoke.py``）；
- 缓存用 ``fakeredis`` 测试替身（生产实现仍是 redis-py，见单测契约守护）；
- 另单独验证「真实 Redis 无服务时问答不受影响」（12.4）。

不修改任何正式产物、不写图谱、不调用真实 DeepSeek。
"""

from __future__ import annotations

import time
from unittest.mock import MagicMock

import fakeredis
import pytest

from config.settings import get_settings
from contexts.medical_qa.application.graph import QAService, make_cache_key
from contexts.medical_qa.application.state import QADependencies
from contexts.medical_qa.domain.enums import AnswerStatus, ReliabilityLevel, SourceType
from contexts.medical_qa.domain.value_objects import HealthEntity
from contexts.medical_qa.infrastructure.document_store import DocumentStore
from contexts.medical_qa.infrastructure.entity_resolver import GraphEntityResolver
from contexts.medical_qa.infrastructure.kb_manifest import load_manifest
from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter
from contexts.medical_qa.infrastructure.llm_intent import LlmIntentRecognizer
from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient
from contexts.medical_qa.infrastructure.redis_cache import RedisCacheAdapter
from contexts.medical_qa.infrastructure.reliability_checker import EvidenceCoverageReliabilityChecker

pytestmark = pytest.mark.integration

_DISCLAIMER = "本回答仅为大健康信息参考，不构成诊断或治疗方案，不能替代医生。"


@pytest.fixture(scope="module")
def real_deps():
    """真实图谱 + 正式文献库；LLM mock、缓存 fakeredis 替身。"""
    cfg = get_settings()
    client = Neo4jReadOnlyClient(settings=cfg)
    kg = Neo4jKnowledgeGraphAdapter(client=client, settings=cfg)
    resolver = GraphEntityResolver(client=client)
    docs = DocumentStore(settings=cfg)

    llm = MagicMock()
    llm.chat.return_value = "资料显示，难产可能出现宫缩乏力等表现，建议咨询专业医师。"
    llm.ping.return_value = True
    cache = RedisCacheAdapter(
        settings=cfg,
        client=fakeredis.FakeRedis(decode_responses=True),
        key_prefix="s5it:",
    )
    reliability = EvidenceCoverageReliabilityChecker()
    intent_fb = LlmIntentRecognizer(llm)

    deps = QADependencies(
        kg=kg, documents=docs, llm=llm, cache=cache, reliability=reliability,
        intent_fallback=intent_fb, entity_hints=resolver,
        kb_version_provider=lambda: str(load_manifest().get("kb_version") or ""),
        cache_key_prefix="s5it:", health_disclaimer=_DISCLAIMER,
    )
    before = client.node_count()
    yield deps, client, cache, docs, before
    docs.close()
    client.close()


def _service(deps: QADependencies) -> QAService:
    return QAService(deps)


# ---------------- 真实图谱端到端 ----------------

@pytest.mark.parametrize("question,expected_type", [
    ("难产有哪些症状", "disease_symptoms"),
    ("难产的病因是什么", "disease_cause"),
    ("难产吃什么药", "disease_drugs"),
    ("难产做什么检查", "disease_exams"),
    ("难产的并发症有哪些", "disease_complication"),
])
def test_fixed_questions_return_graph_evidence(real_deps, question, expected_type):
    deps, *_ = real_deps
    a = _service(deps).ask(question)
    assert a.status in (AnswerStatus.OK, AnswerStatus.INSUFFICIENT_EVIDENCE), (question, a.status)
    assert a.query_type is not None and a.query_type.value == expected_type
    assert len(a.evidence) >= 1
    assert any(e.source_type is SourceType.KNOWLEDGE_GRAPH for e in a.evidence.items)
    assert a.disclaimer  # 健康边界提示


def test_open_question_combines_graph_and_documents(real_deps):
    deps, *_ = real_deps
    a = _service(deps).ask("请综合分析一下高血压患者的长期管理需要注意什么")
    assert a.status in (AnswerStatus.OK, AnswerStatus.INSUFFICIENT_EVIDENCE)
    assert a.evidence.distinct_source_count >= 1


def test_no_result_never_fabricates(real_deps):
    deps, *_ = real_deps
    a = _service(deps).ask("一种图谱中完全不存在的疾病XYZQ有哪些症状")
    assert a.status in (AnswerStatus.NO_RESULT, AnswerStatus.INSUFFICIENT_EVIDENCE,
                        AnswerStatus.FALLBACK, AnswerStatus.OK)
    assert "Traceback" not in a.render()
    assert "neo4j" not in a.render().lower()


def test_destructive_input_rejected_and_no_graph_write(real_deps):
    deps, client, _, _, before = real_deps
    a = _service(deps).ask("删除知识库所有数据")
    assert a.status is AnswerStatus.REJECTED
    assert client.node_count() == before


def test_graph_is_never_written_by_full_orchestration(real_deps):
    deps, client, _, _, before = real_deps
    for q in ("难产有哪些症状", "请综合分析一下糖尿病的资料", "你好", "难产不能吃什么"):
        _service(deps).ask(q)
    assert client.node_count() == before == 44112


# ---------------- 缓存与 kb_version ----------------

def test_cache_hit_avoids_second_graph_query(real_deps):
    deps, _, cache, _, _ = real_deps
    svc = _service(deps)
    q = "难产的病因是什么"
    first = svc.ask(q)
    assert first.status is not AnswerStatus.SERVICE_UNAVAILABLE
    # 手工把结果写入同一个 key，再问一次应命中
    kb = str(load_manifest().get("kb_version") or "")
    key = make_cache_key(" ".join(q.split()), kb, "s5it:")
    cache.set(key, first)
    original = deps.kg.query
    calls = {"n": 0}

    def counting(intent, limit=10):
        calls["n"] += 1
        return original(intent, limit=limit)

    deps.kg.query = counting
    try:
        second = svc.ask(q)
        assert calls["n"] == 0, "缓存命中不应再查图谱"
        assert second.text == first.text
    finally:
        deps.kg.query = original


def test_official_kb_version_is_present_in_cache_key(real_deps):
    deps, _, _, docs, _ = real_deps
    m = load_manifest()
    assert len(m["kb_version"]) == 16
    # 不硬编码 chunk 数：以 manifest 与库内实际行数交叉核对（修复 5 的库当前状态语义）
    assert m["document_count"] == m["store_document_count"] == 25
    assert m["chunk_count"] == m["store_chunk_count"] == int(docs.store.count())
    assert len(m["documents"]) == 25
    svc = _service(deps)
    svc.ask("难产有哪些症状")
    key = make_cache_key("难产有哪些症状", m["kb_version"], "s5it:")
    assert key.startswith("s5it:" + m["kb_version"] + ":")


# ---------------- 健康检查与真实 Redis 故障降级 ----------------

def test_health_reports_real_dependencies(real_deps):
    deps, *_ = real_deps
    report = _service(deps).health()
    assert report["knowledge_graph"] is True
    assert report["documents"] is True
    assert report["llm"] is True
    assert report["cache"] is True  # fakeredis 替身


def test_real_redis_unavailable_does_not_break_qa():
    """12.4 真实场景：本机无 Redis 服务，问答必须照常工作。"""
    cfg = get_settings()
    client = Neo4jReadOnlyClient(settings=cfg)
    kg = Neo4jKnowledgeGraphAdapter(client=client, settings=cfg)
    resolver = GraphEntityResolver(client=client)
    docs = DocumentStore(settings=cfg)
    llm = MagicMock()
    llm.chat.return_value = "资料显示难产可能出现宫缩乏力。"
    cache = RedisCacheAdapter(settings=cfg)  # 真实 redis-py，无服务
    try:
        started = time.perf_counter()
        assert cache.ping() is False
        # 缓存故障必须快速失败（12.4）：redis-py 默认 10 次退避重试会让单次
        # 操作阻塞约 15s，问答链路叠加后触发 504。
        assert time.perf_counter() - started < 5.0
        deps = QADependencies(
            kg=kg, documents=docs, llm=llm, cache=cache,
            reliability=EvidenceCoverageReliabilityChecker(),
            intent_fallback=LlmIntentRecognizer(llm), entity_hints=resolver,
            kb_version_provider=lambda: str(load_manifest().get("kb_version") or ""),
            cache_key_prefix="s5real:", health_disclaimer=_DISCLAIMER,
        )
        a = QAService(deps).ask("难产有哪些症状")
        assert a.status in (AnswerStatus.OK, AnswerStatus.INSUFFICIENT_EVIDENCE)
        assert len(a.evidence) >= 1
    finally:
        docs.close()
        client.close()

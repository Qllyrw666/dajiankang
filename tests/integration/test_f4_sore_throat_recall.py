"""F4 集成回归：真实 Neo4j + 真实 Milvus Lite + 真实 BGE-M3/LLM 的「嗓子疼」召回。

用户裁决的验收口径（真实 HTTP，不使用替身）：
- HTTP 200；answer 非空且带免责声明；
- sources 同时包含 knowledge_graph 与 medical_document；
- status 不是 no_result / rejected（优先 ok；若只到 insufficient_evidence 需能解释）。

链路级断言：口语「嗓子疼」经同义词扩展落到库内 Symptom（咽痛/喉咙痛），
意图为 symptom_diseases，路由必须同时查图谱与文献。

注意：Milvus Lite 单进程独占 —— 运行前必须停掉 API 服务，否则连接失败。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from config.settings import get_settings
from contexts.medical_qa.composition import build_service
from contexts.medical_qa.domain.enums import QueryType
from contexts.medical_qa.domain.services import RuleBasedIntentRecognizer
from contexts.medical_qa.domain.value_objects import Question
from contexts.medical_qa.infrastructure.entity_resolver import GraphEntityResolver
from contexts.medical_qa.interfaces.app import create_app

pytestmark = pytest.mark.integration

ASK = f"{get_settings().api_prefix}/ask"

VARIANTS = (
    "嗓子疼是什么情况？",
    "嗓子疼可能是什么病？",
    "喉咙痛是什么原因？",
    "咽痛是什么情况？",
)

_DISCLAIMER_KEY = "本回答仅为大健康信息参考"


@pytest.fixture(scope="module")
def service():
    svc = build_service()
    try:
        health = svc.health()
        if not (health.get("knowledge_graph") and health.get("documents")):
            pytest.skip(f"真实依赖不可用（Neo4j/Milvus）: {health}")
        yield svc
    finally:
        svc.close()


@pytest.fixture(scope="module")
def client(service):
    app = create_app(service=service, enable_rate_limit=False)
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def recognizer():
    return RuleBasedIntentRecognizer()


def test_colloquial_symptom_resolves_to_library_name(service):
    """「嗓子疼」不在图谱名称表里，靠代码侧同义词表落到真实 Symptom 节点。"""
    resolver = GraphEntityResolver(client=service.dependencies.kg.client)
    hits = resolver.resolve(Question.of("嗓子疼是什么情况？"))
    assert hits, "口语症状应产出实体提示"
    assert hits[0].type.value == "symptom"
    assert hits[0].name in {"咽痛", "喉咙痛"}


def test_colloquial_symptom_intent_is_symptom_diseases(service, recognizer):
    resolver = GraphEntityResolver(client=service.dependencies.kg.client)
    question = Question.of("嗓子疼是什么情况？")
    intent = recognizer.recognize(question, resolver.resolve(question))
    assert intent.query_type is QueryType.SYMPTOM_DISEASES
    assert intent.subject.name in {"咽痛", "喉咙痛"}


@pytest.mark.parametrize("question", VARIANTS)
def test_sore_throat_answers_with_both_sources(client, question):
    response = client.post(ASK, json={"question": question})
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["status"] not in {"no_result", "rejected"}, body["status"]
    assert body["query_type"] == "symptom_diseases", body["query_type"]
    assert body["answer"].strip(), "answer 不得为空"
    assert _DISCLAIMER_KEY in body["answer"], "answer 必须带免责声明"
    assert set(body["sources"]) >= {"knowledge_graph", "medical_document"}, body["sources"]
    assert body["evidence_count"] >= 2

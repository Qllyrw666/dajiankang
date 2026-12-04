"""P1 契约测试：``/api/v1/meta`` 与结构化依据（``?include_evidence=1``）。

锁定三件事：
1. ``/meta`` 覆盖全部后端枚举，且标签是中文字面量而非枚举值（防前端再硬编码漂移）；
2. 默认 ``/ask`` 响应仍是既有 9 字段——新增的 ``evidence`` 只在显式请求时出现；
3. 结构化依据只暴露「来源类型 / 来源名 / 摘录 / 分数」，不带 ``locator`` 与目录路径。

纯单元：替身服务，不连 Neo4j / Milvus / LLM / Redis。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from config.settings import get_settings
from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.domain.enums import (
    QUERY_TYPE_LABELS,
    RELIABILITY_LABELS,
    SOURCE_TYPE_LABELS,
    QueryType,
    ReliabilityLevel,
    SourceType,
)
from contexts.medical_qa.domain.value_objects import Evidence, EvidenceBundle
from contexts.medical_qa.interfaces.app import create_app
from contexts.medical_qa.interfaces.schemas import (
    EVIDENCE_EXCERPT_CHARS,
    EVIDENCE_MAX_ITEMS,
    AskResponse,
    MetaResponse,
)

pytestmark = pytest.mark.unit

_PREFIX = get_settings().api_prefix


class _StubService:
    """只实现接口层用到的两个方法，签名与真实 QAService 的最小子集一致。"""

    def __init__(self, answer: Answer) -> None:
        self._answer = answer

    def ask(self, question: str) -> Answer:
        return self._answer

    def health(self) -> dict[str, bool]:
        return {"knowledge_graph": True, "documents": True, "llm": True, "cache": True}


def _client(answer: Answer | None = None) -> TestClient:
    app = create_app(service=_StubService(answer) if answer else None, enable_rate_limit=False)
    return TestClient(app, raise_server_exceptions=False)


def _answer_with_evidence(count: int = 12) -> Answer:
    bundle = EvidenceBundle()
    for index in range(count):
        bundle.add(
            Evidence(
                content="依据内容" * (index + 1),
                source_type=SourceType.MEDICAL_DOCUMENT,
                source_name=f"D:/internal/path/论文{index}.pdf",
                locator=f"第{index + 1}页/块{index}",
                score=index / 10,
            )
        )
    return Answer.success(
        "资料显示这样。",
        evidence=bundle,
        query_type=QueryType.DISEASE_SYMPTOMS,
        reliability=ReliabilityLevel.PARTIALLY_SUPPORTED,
    )


# ---------------- /meta ----------------

def test_meta_covers_every_enum_value():
    with _client() as client:
        response = client.get(f"{_PREFIX}/meta")

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == set(MetaResponse.model_fields)

    assert {item["value"] for item in body["query_types"]} == {item.value for item in QueryType}
    assert {item["value"] for item in body["sources"]} == {item.value for item in SourceType}
    assert {item["value"] for item in body["reliability_levels"]} == {
        item.value for item in ReliabilityLevel
    }


def test_meta_labels_are_translated_not_raw_values():
    with _client() as client:
        body = client.get(f"{_PREFIX}/meta").json()

    for section in ("query_types", "sources", "reliability_levels"):
        for item in body[section]:
            assert item["label"].strip(), item
            assert item["label"] != item["value"], item

    # 标签口径与领域层完全一致，避免「两处各写一遍」
    assert {i["value"]: i["label"] for i in body["query_types"]} == {
        item.value: label for item, label in QUERY_TYPE_LABELS.items()
    }
    assert {i["value"]: i["label"] for i in body["sources"]} == {
        item.value: label for item, label in SOURCE_TYPE_LABELS.items()
    }
    assert {i["value"]: i["label"] for i in body["reliability_levels"]} == {
        item.value: label for item, label in RELIABILITY_LABELS.items()
    }


def test_meta_exposes_limits_and_no_internal_details():
    with _client() as client:
        response = client.get(f"{_PREFIX}/meta")

    body = response.json()
    assert body["max_question_length"] == get_settings().max_question_length
    assert body["disclaimer"].strip()

    lowered = response.text.lower()
    for term in ("api_key", "password", "sk-", "neo4j://", "traceback", "cypher"):
        assert term not in lowered, f"/meta 泄露内部信息: {term}"


# ---------------- 结构化依据 ----------------

def test_evidence_is_absent_by_default():
    with _client(_answer_with_evidence()) as client:
        response = client.post(f"{_PREFIX}/ask", json={"question": "难产有哪些症状"})

    assert response.status_code == 200, response.text
    body = response.json()
    # 默认字段集保持既有 9 字段，老客户端不受影响
    assert set(body) == {
        "answer", "status", "reliability", "notices", "query_type",
        "evidence_count", "sources", "degraded", "request_id",
    }
    assert "evidence" not in body


def test_evidence_returned_when_requested():
    with _client(_answer_with_evidence()) as client:
        response = client.post(
            f"{_PREFIX}/ask?include_evidence=1", json={"question": "难产有哪些症状"}
        )

    assert response.status_code == 200, response.text
    body = response.json()
    items = body["evidence"]
    assert isinstance(items, list) and items
    assert len(items) == min(EVIDENCE_MAX_ITEMS, body["evidence_count"])
    assert set(items[0]) == {"source_type", "source_name", "excerpt", "score"}
    assert items[0]["source_type"] in {item.value for item in SourceType}
    # 按 score 倒序取前 N 条
    assert items[0]["score"] >= items[-1]["score"]


def test_evidence_strips_locator_and_directory_path():
    with _client(_answer_with_evidence()) as client:
        response = client.post(
            f"{_PREFIX}/ask?include_evidence=1", json={"question": "难产有哪些症状"}
        )

    body = response.json()
    for item in body["evidence"]:
        assert "/" not in item["source_name"] and "\\" not in item["source_name"]
        assert item["source_name"].endswith(".pdf")
        assert len(item["excerpt"]) <= EVIDENCE_EXCERPT_CHARS

    # locator 形如「第1页/块0」属内部定位信息，不得出现在响应里
    assert "块0" not in response.text
    assert "locator" not in response.text


def test_knowledge_graph_source_name_uses_entity():
    """图谱模板名（知识图谱/Disease）对用户无意义，应改用 metadata 里的实体名。"""
    bundle = EvidenceBundle()
    bundle.add(
        Evidence(
            content="难产 临床表现 产程延长",
            source_type=SourceType.KNOWLEDGE_GRAPH,
            source_name="知识图谱/Disease",
            locator="disease_symptoms",
            metadata={"entity": "难产"},
        )
    )
    answer = Answer.success(
        "资料显示。", evidence=bundle, query_type=QueryType.DISEASE_SYMPTOMS
    )

    with _client(answer) as client:
        body = client.post(f"{_PREFIX}/ask?include_evidence=1", json={"question": "难产"}).json()

    assert body["evidence"][0]["source_name"] == "难产"


def test_meta_declares_conversation_memory_flag():
    with _client() as client:
        body = client.get(f"{_PREFIX}/meta").json()

    assert body["conversation_memory"] is get_settings().enable_conversation_memory


def test_meta_declares_optional_dependencies():
    """降级口径由后端给：缓存不可用 ≠ 服务故障，前端不再自己硬编码。"""
    with _client() as client:
        body = client.get(f"{_PREFIX}/meta").json()

    assert body["optional_dependencies"] == ["cache"]


def test_include_evidence_accepts_only_boolean():
    """非法查询参数也要走统一错误体，不能漏出 FastAPI 原生 422。"""
    with _client(_answer_with_evidence()) as client:
        response = client.post(
            f"{_PREFIX}/ask?include_evidence=abc", json={"question": "难产有哪些症状"}
        )

    assert response.status_code == 400, response.text
    body = response.json()
    assert set(body) == {"code", "message", "request_id"}
    assert body["code"] == "INVALID_REQUEST"


def test_include_evidence_false_keeps_default_shape():
    with _client(_answer_with_evidence()) as client:
        body = client.post(
            f"{_PREFIX}/ask?include_evidence=0", json={"question": "难产有哪些症状"}
        ).json()

    assert "evidence" not in body
    assert set(body) == {
        "answer", "status", "reliability", "notices", "query_type",
        "evidence_count", "sources", "degraded", "request_id",
    }


def test_ask_response_model_fields_include_optional_evidence():
    assert "evidence" in AskResponse.model_fields
    assert AskResponse.model_fields["evidence"].default is None


def test_meta_has_literal_key_set_and_settings_values():
    """字面 key 集：``set(body) == set(MetaResponse.model_fields)`` 只证明自洽，
    锁不住"字段被删/改名"；这里把契约写死，并核对两个值确实来自配置而非硬编码。"""
    with _client() as client:
        body = client.get(f"{_PREFIX}/meta").json()

    assert set(body) == {
        "query_types",
        "sources",
        "reliability_levels",
        "max_question_length",
        "disclaimer",
        "conversation_memory",
        "trace_available",
        "optional_dependencies",
    }
    assert body["max_question_length"] == get_settings().max_question_length
    assert body["disclaimer"] == get_settings().health_disclaimer


def test_evidence_requested_but_empty_returns_empty_list():
    """显式请求且没有任何依据 → ``[]``（可预测），默认请求仍不出现该键。"""
    answer = Answer.success(
        "资料不足。",
        evidence=EvidenceBundle(),
        query_type=QueryType.DISEASE_SYMPTOMS,
        reliability=ReliabilityLevel.UNSUPPORTED,
    )
    with _client(answer) as client:
        requested = client.post(
            f"{_PREFIX}/ask?include_evidence=1", json={"question": "难产"}
        ).json()
        default = client.post(f"{_PREFIX}/ask", json={"question": "难产"}).json()

    assert requested["evidence"] == []
    assert "evidence" not in default


def test_evidence_score_is_passed_through_without_rescaling():
    """``score`` 只作排序/诊断口径：接口层不缩放、不裁剪、不改语义。"""
    bundle = EvidenceBundle()
    for score in (0.25, 0.9, 1.0):
        bundle.add(
            Evidence(
                content="依据内容",
                source_type=SourceType.KNOWLEDGE_GRAPH,
                source_name="知识图谱",
                score=score,
            )
        )
    answer = Answer.success(
        "资料显示。", evidence=bundle, query_type=QueryType.DISEASE_SYMPTOMS
    )

    with _client(answer) as client:
        items = client.post(
            f"{_PREFIX}/ask?include_evidence=1", json={"question": "难产"}
        ).json()["evidence"]

    assert [item["score"] for item in items] == [1.0, 0.9, 0.25]
    assert all(0 <= item["score"] <= 1 for item in items)

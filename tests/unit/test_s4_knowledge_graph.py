"""S4-2 单元测试：KnowledgeGraphPort 适配器（mock 客户端，不连 Neo4j）。

覆盖：端口契约、18 类模板选择、参数化、结果映射、list 属性展开、
占位符/空值过滤、去重、limit、空结果不编造、非固定类型拒绝、
破坏性实体名拦截、依赖故障冒泡、不泄露内部信息。
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from contexts.medical_qa.domain.enums import (
    FIXED_QUERY_TYPES,
    EntityType,
    QueryType,
    SourceType,
)
from contexts.medical_qa.domain.ports import KnowledgeGraphPort
from contexts.medical_qa.domain.value_objects import HealthEntity, Intent
from contexts.medical_qa.infrastructure.cypher_templates import CYPHER_TEMPLATES
from contexts.medical_qa.infrastructure.errors import ServiceUnavailableError
from contexts.medical_qa.infrastructure.knowledge_graph import (
    MAX_RESULT_LIMIT,
    Neo4jKnowledgeGraphAdapter,
)

pytestmark = pytest.mark.unit

# 显式标注类型，避免 pytest.mark.parametrize 上下文推断把 lambda 参数推成 object。
_SORTED_FIXED_TYPES: list[QueryType] = sorted(FIXED_QUERY_TYPES, key=lambda q: q.value)

_SUBJECT_TYPE = {
    QueryType.SYMPTOM_DISEASES: EntityType.SYMPTOM,
    QueryType.FOOD_DISEASES_RESTRICTED: EntityType.FOOD,
    QueryType.FOOD_DISEASES_RECOMMENDED: EntityType.FOOD,
    QueryType.DRUG_DISEASES: EntityType.DRUG,
    QueryType.EXAM_DISEASES: EntityType.EXAM,
}


def make_intent(
    query_type: QueryType = QueryType.DISEASE_SYMPTOMS,
    name: str = "难产",
) -> Intent:
    entity_type = _SUBJECT_TYPE.get(query_type, EntityType.DISEASE)
    return Intent(query_type=query_type, subject=HealthEntity(name, entity_type))


@pytest.fixture
def client() -> MagicMock:
    c = MagicMock()
    c.query.return_value = [{"value": "呼吸困难"}]
    c.ping.return_value = True
    c.database = "ai0923"
    return c


@pytest.fixture
def adapter(client: MagicMock) -> Neo4jKnowledgeGraphAdapter:
    return Neo4jKnowledgeGraphAdapter(client=client)


def test_adapter_satisfies_domain_port(adapter):
    assert isinstance(adapter, KnowledgeGraphPort)


@pytest.mark.parametrize("query_type", _SORTED_FIXED_TYPES)
def test_every_fixed_type_uses_its_whitelisted_template(client, query_type):
    c = MagicMock()
    c.query.return_value = [{"value": "示例结果"}]
    c.database = "ai0923"
    a = Neo4jKnowledgeGraphAdapter(client=c)
    intent = make_intent(query_type)
    evidences = a.query(intent, limit=7)

    assert len(evidences) == 1
    cypher, params = c.query.call_args.args
    assert cypher == CYPHER_TEMPLATES[query_type].cypher
    assert params == {"name": intent.subject.name, "limit": 7}
    # 实体名绝不出现在 Cypher 文本里（只作参数）
    assert intent.subject.name not in cypher
    assert "$name" in cypher and "$limit" in cypher


def test_evidence_fields_and_no_internal_leakage(adapter, client):
    ev = adapter.query(make_intent())[0]
    assert ev.content == "呼吸困难"
    assert ev.source_type is SourceType.KNOWLEDGE_GRAPH
    assert ev.source_name == "知识图谱/Disease"
    assert ev.locator == "has_symptom"
    assert ev.score == 1.0
    assert ev.is_traceable
    meta = dict(ev.metadata)
    assert meta["query_type"] == "disease_symptoms"
    assert meta["entity"] == "难产"
    assert meta["subject_label"] == "Disease"
    assert meta["locator"] == "has_symptom"
    assert set(meta) == {
        "query_type", "entity", "entity_type", "subject_label", "locator",
    }
    # 不含 URI / 口令 / Cypher / 堆栈 / 模块名
    blob = str(meta) + ev.source_name
    for secret in ("neo4j://", "password", "MATCH (", "DETACH DELETE", "Traceback"):
        assert secret not in blob


def test_list_property_is_flattened(client):
    """cure_way 是 list 属性，摊平成多条 Evidence。"""
    client.query.return_value = [{"value": ["手术治疗", "支持性治疗"]}]
    a = Neo4jKnowledgeGraphAdapter(client=client)
    evs = a.query(make_intent(QueryType.DISEASE_TREATMENT))
    assert [e.content for e in evs] == ["手术治疗", "支持性治疗"]
    assert all(e.locator == "cure_way" for e in evs)


def test_placeholder_null_and_empty_values_are_dropped(client):
    """10.3：占位符「—」/ 空串 / None 不得作为依据返回。"""
    client.query.return_value = [
        {"value": "—"}, {"value": ""}, {"value": None},
        {"value": "  "}, {"value": "有效信息"}, {"value": "-"},
    ]
    a = Neo4jKnowledgeGraphAdapter(client=client)
    evs = a.query(make_intent(QueryType.DISEASE_CAUSE))
    assert [e.content for e in evs] == ["有效信息"]


def test_duplicate_contents_are_deduped(client):
    client.query.return_value = [
        {"value": "呼吸困难"}, {"value": "呼吸困难"}, {"value": "胸痛"},
    ]
    a = Neo4jKnowledgeGraphAdapter(client=client)
    assert [e.content for e in a.query(make_intent())] == ["呼吸困难", "胸痛"]


@pytest.mark.parametrize(
    "limit,expected",
    [(3, 3), (1, 1), (0, 1), (-5, 1), (9999, MAX_RESULT_LIMIT), ("bad", 10)],
)
def test_limit_is_sanitized_and_applied(client, limit, expected):
    client.query.return_value = [{"value": f"结果{i}"} for i in range(120)]
    a = Neo4jKnowledgeGraphAdapter(client=client)
    evs = a.query(make_intent(), limit=limit)
    assert len(evs) == expected
    assert client.query.call_args.args[1]["limit"] == expected


def test_empty_result_returns_empty_list_without_fabrication(client):
    client.query.return_value = []
    a = Neo4jKnowledgeGraphAdapter(client=client)
    assert a.query(make_intent(QueryType.DISEASE_AVOID_FOOD)) == []
    # 不得返回任何模板/提示型证据
    assert all(e.source_type is SourceType.KNOWLEDGE_GRAPH for e in a.query(make_intent()))


@pytest.mark.parametrize(
    "query_type",
    [
        QueryType.OPEN_QUESTION,
        QueryType.DIRECT_ANSWER,
        QueryType.REJECTED,
        QueryType.UNKNOWN,
    ],
)
def test_non_fixed_types_are_rejected_without_query(client, query_type):
    a = Neo4jKnowledgeGraphAdapter(client=client)
    assert a.query(make_intent(query_type)) == []
    client.query.assert_not_called()


@pytest.mark.parametrize(
    "malicious",
    [
        "难产'}) MATCH (n) DETACH DELETE n //",
        "难产; MATCH (n) DELETE n",
        "难产--注释",
        "难产/*x*/",
        "难产\nRETURN 1",
        "",
        "   ",
    ],
)
def test_unsafe_entity_names_are_rejected_without_query(client, malicious):
    a = Neo4jKnowledgeGraphAdapter(client=client)
    intent = Intent(
        query_type=QueryType.DISEASE_SYMPTOMS,
        subject=HealthEntity(malicious, EntityType.DISEASE),
    )
    assert a.query(intent) == []
    client.query.assert_not_called()


def test_real_entity_names_with_punctuation_are_allowed(client):
    """真实图谱名称含括号/冒号/逗号，不能被安全校验误伤（NFKC 由 domain 负责）。"""
    import unicodedata

    a = Neo4jKnowledgeGraphAdapter(client=client)
    for name in (
        "血管性血友病因子抗原（vWF:,Ag）",
        "猪肉(瘦)",
        "海参（水浸）",
        "萝卜糯米粥",
    ):
        intent = Intent(
            query_type=QueryType.EXAM_DISEASES,
            subject=HealthEntity(name, EntityType.EXAM),
        )
        a.query(intent)
        assert client.query.call_args.args[1]["name"] == unicodedata.normalize("NFKC", name)


def test_fullwidth_graph_name_is_resolved_via_fallback(client):
    """NFKC 把全角括号转半角 → 精确匹配落空 → 反查原始名并用原始名重试。"""
    FULLWIDTH = "血管性血友病因子抗原（vWF:,Ag）"
    HALFWIDTH = "血管性血友病因子抗原(vWF:,Ag)"
    calls: list[tuple[str, dict]] = []

    def fake_query(cypher, parameters=None, **kwargs):
        params = dict(parameters or {})
        calls.append((cypher, params))
        if "CONTAINS $fragment" in cypher:
            return [{"name": FULLWIDTH}]
        if params.get("name") == FULLWIDTH:
            return [{"value": "获得性血小板功能障碍"}]
        return []

    client.query.side_effect = fake_query
    a = Neo4jKnowledgeGraphAdapter(client=client)
    intent = make_intent(QueryType.EXAM_DISEASES, FULLWIDTH)
    evs = a.query(intent)

    assert [e.content for e in evs] == ["获得性血小板功能障碍"]
    assert evs[0].metadata["entity"] == FULLWIDTH
    assert calls[0][1]["name"] == HALFWIDTH          # 第一次：NFKC 后半角名
    assert "CONTAINS $fragment" in calls[1][0]        # 第二次：名称反查（参数化）
    assert calls[1][1]["fragment"] == "血管性血友病因子抗原"
    assert calls[2][1]["name"] == FULLWIDTH          # 第三次：用原始名重试


def test_lookup_failure_does_not_turn_empty_result_into_service_error(client):
    """反查自身失败时仍返回 []（无依据），不伪装成依赖故障。"""
    calls = []

    def fake_query(cypher, parameters=None, **kwargs):
        calls.append(cypher)
        if "CONTAINS $fragment" in cypher:
            raise ServiceUnavailableError()
        return []

    client.query.side_effect = fake_query
    a = Neo4jKnowledgeGraphAdapter(client=client)
    assert a.query(make_intent(QueryType.DISEASE_AVOID_FOOD)) == []
    assert any("CONTAINS $fragment" in c for c in calls)


def test_service_failure_is_not_swallowed(client):
    """依赖故障必须冒泡给 S5 降级链，不能伪装成「无依据」。"""
    client.query.side_effect = ServiceUnavailableError()
    a = Neo4jKnowledgeGraphAdapter(client=client)
    with pytest.raises(ServiceUnavailableError):
        a.query(make_intent())


def test_ping_delegates_and_close_only_owned_client(client):
    a = Neo4jKnowledgeGraphAdapter(client=client)
    assert a.ping() is True
    client.ping.assert_called_once()
    a.close()
    client.close.assert_not_called()  # 外部注入的客户端由调用方管理

    with patch(
        "contexts.medical_qa.infrastructure.knowledge_graph.Neo4jReadOnlyClient"
    ) as factory:
        owned = Neo4jKnowledgeGraphAdapter()  # 未注入 → 适配器自有的客户端
        owned.close()
        factory.return_value.close.assert_called_once()

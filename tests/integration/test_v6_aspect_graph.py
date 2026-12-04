"""v6 集成测试：面向检索在**真实图谱**（ai0923，只读）上的行为。

覆盖「科室」垂直切片的最小闭环证据层：
- 正向：低钙血症 → 血液科 / 内科（属性 + 关系两通道），不得出现内分泌科；
- 反向：心内科 → 疾病列表 + 计数证据（一条 Cypher 拿总数与首页）；
- 数据缺口：厂商面一条 Cypher 都不发；
- list 属性：证据里不得出现 Python 字面量 ``['内科', '血液科']``。

跳过条件：Neo4j 服务不可用（离线 CI）。有库时必须实际 PASS。
"""

from __future__ import annotations

import pytest

from contexts.medical_qa.domain.enums import EntityType
from contexts.medical_qa.domain.value_objects import HealthEntity
from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter
from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def client():
    cli = Neo4jReadOnlyClient()
    try:
        cli.query("RETURN 1 AS ok")
    except Exception:  # noqa: BLE001 - 无库即跳过（离线 CI）
        pytest.skip("Neo4j 不可用，跳过 v6 面向检索集成测试")
    yield cli
    cli.close()


@pytest.fixture(scope="module")
def adapter(client) -> Neo4jKnowledgeGraphAdapter:
    return Neo4jKnowledgeGraphAdapter(client=client)


def _department(adapter: Neo4jKnowledgeGraphAdapter, name: str):
    return adapter.query_subgraph(
        entities=[HealthEntity(name, EntityType.DISEASE)],
        facets=("department",),
        hops=1,
        limit=10,
    )


def test_hypocalcemia_department_comes_from_graph(adapter):
    """缺陷复现点：图谱给血液科/内科，模型曾用常识写成内分泌科。"""
    evidences = _department(adapter, "低钙血症")
    values = {item.metadata.get("value") for item in evidences}
    assert {"血液科"} <= values or {"内科", "血液科"} & values
    assert "内分泌科" not in values
    # 两条通道都要有：属性（分诊口径）与关系（图谱科室）
    relations = {item.metadata.get("relation") for item in evidences}
    assert "cure_department" in relations
    assert "belongs_to" in relations


def test_list_property_is_not_leaked_as_python_literal(adapter):
    evidences = _department(adapter, "低钙血症")
    assert evidences
    for item in evidences:
        assert "[" not in item.content and "']" not in item.content, item.content


def test_department_reverse_lists_diseases_with_count(adapter):
    evidences = adapter.query_subgraph(
        entities=[HealthEntity("心内科", EntityType.DEPARTMENT)],
        facets=("department",),
        hops=1,
        limit=40,
    )
    assert evidences, "心内科应能反查到疾病"
    counted = [e for e in evidences if e.metadata.get("direction") == "count"]
    assert counted, "反向列表必须带计数证据，否则无法回答「共 N 种」"
    total = int(counted[0].metadata.get("total") or 0)
    assert total == 328, "心内科在库内的疾病数（2026-12-04 实测）"
    items = [e for e in evidences if e.metadata.get("direction") == "in"]
    assert len(items) == 12, "单面查询要能列前 12 条（不再被 reserved=2 卡住）"
    assert "共" in counted[0].content
    # 计数句与条目都要成句：值是疾病名，谓词是「就诊科室」
    assert counted[0].content.startswith("心内科 关联疾病 共")
    assert any("就诊科室 心内科" in e.content for e in evidences)


def test_manufacturer_facet_issues_nothing(adapter):
    """数据缺口：drugs_of 不产模板，厂商面查不到任何东西。"""
    assert adapter.query_subgraph(
        entities=[HealthEntity("感冒", EntityType.DISEASE)],
        facets=("manufacturer",),
        hops=1,
        limit=10,
    ) == []


def test_cold_department_is_non_empty(adapter):
    values = {item.metadata.get("value") for item in _department(adapter, "感冒")}
    assert "呼吸内科" in values

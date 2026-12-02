"""S2-1 集成测试：Neo4j 只读客户端与 schema 探查。

依赖真实 Neo4j 服务；服务不可用时 SKIP（保证离线环境全量 pytest 仍可跑），
本次 S2 验收在当前环境要求实际 PASS，报告中区分 PASS / SKIP。
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from neo4j import READ_ACCESS

from config.settings import get_settings
from contexts.medical_qa.infrastructure.errors import (
    ServiceUnavailableError,
    UnsafeQueryError,
)
from contexts.medical_qa.infrastructure.graph_schema_probe import GraphSchemaProbe
from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient

pytestmark = pytest.mark.integration

EXPECTED_LABELS = {
    "Check", "Department", "Disease", "Drug", "Food", "Producer", "Symptom",
}
EXPECTED_RELATIONS = {
    "acompany_with", "belongs_to", "command_drug", "do_eat", "drugs_of",
    "has_symptom", "need_check", "no_eat", "recommand_drug", "recommand_eat",
}


@pytest.fixture(scope="module")
def client():
    instance = Neo4jReadOnlyClient()
    if not instance.ping():
        instance.close()
        pytest.skip("Neo4j 服务不可用（离线环境跳过 S2-1 集成测试）")
    yield instance
    instance.close()


def test_ping_true(client):
    assert client.ping() is True


def test_basic_read_queries(client):
    assert client.query("RETURN 1 AS ok") == [{"ok": 1}]
    assert client.node_count() > 0


def test_schema_probe_covers_all_labels_and_relations(client):
    report = GraphSchemaProbe(client).run()
    found_labels = {item.label for item in report.labels}
    found_relations = {item.name for item in report.relations}
    assert EXPECTED_LABELS <= found_labels, f"缺少标签: {EXPECTED_LABELS - found_labels}"
    assert EXPECTED_RELATIONS <= found_relations, f"缺少关系: {EXPECTED_RELATIONS - found_relations}"
    assert all(item.properties for item in report.labels), "存在没有任何属性的标签"
    assert all(item.combos for item in report.relations), "存在没有方向信息的关系"
    assert all(item.node_count >= 0 for item in report.labels)


def test_probe_is_read_only_zero_write(client):
    before = client.node_count()
    report = GraphSchemaProbe(client).run()
    after = client.node_count()
    assert before == after
    assert report.is_consistent
    assert report.total_nodes_before == before
    assert report.total_nodes_after == after


@pytest.mark.parametrize(
    "cypher",
    [
        "CREATE (n:Probe) RETURN n",
        "MATCH (n) DETACH DELETE n",
        "MATCH (n) SET n.name = 'x'",
        "MERGE (n:Probe {name:'x'}) RETURN n",
        "MATCH (n) REMOVE n.name",
        "LOAD CSV FROM 'file:///x.csv' AS row RETURN row",
        "CALL dbms.components() YIELD name RETURN name",
        "CALL apoc.load.json('x') YIELD value RETURN value",
        "",
    ],
)
def test_write_statements_are_rejected(client, cypher):
    with pytest.raises(UnsafeQueryError) as excinfo:
        client.query(cypher)
    message = str(excinfo.value)
    if cypher:
        assert cypher not in message, "异常消息不得回显查询语句"
    assert "Traceback" not in message
    assert excinfo.value.code == "UNSAFE_QUERY"


@pytest.mark.parametrize(
    "cypher",
    [
        "CALL db.labels() YIELD label RETURN label ORDER BY label",
        "MATCH (n:Disease) RETURN count(n) AS c",
        "MATCH (a)-[r:has_symptom]->(b) RETURN labels(a) AS la, labels(b) AS lb, count(*) AS c LIMIT 1",
        "RETURN 1 AS ok;",
    ],
)
def test_readonly_cypher_is_not_blocked(client, cypher):
    rows = client.query(cypher)
    assert isinstance(rows, list)


def test_session_forces_read_access_mode():
    """服务端只读是硬保证：验证每次会话都以 AccessMode.READ 打开。"""
    instance = Neo4jReadOnlyClient()
    fake_driver = MagicMock()
    fake_session = MagicMock()
    fake_driver.session.return_value.__enter__ = MagicMock(return_value=fake_session)
    fake_driver.session.return_value.__exit__ = MagicMock(return_value=False)
    fake_result = MagicMock()
    fake_result.__iter__ = MagicMock(return_value=iter([]))
    fake_session.run.return_value = fake_result
    instance._driver = fake_driver

    instance.query("MATCH (n) RETURN n LIMIT 1", {"x": 1}, timeout=3.0)

    _, kwargs = fake_driver.session.call_args
    assert kwargs["default_access_mode"] == READ_ACCESS
    assert kwargs["database"] == instance.database
    assert fake_session.run.call_args.kwargs["timeout"] == 3.0
    assert fake_session.run.call_args.args[1] == {"x": 1}


def test_ping_returns_false_on_unreachable_service():
    """12.1：连接失败/超时不抛未包装异常，返回 False 供降级使用。"""
    instance = Neo4jReadOnlyClient(uri="neo4j://127.0.0.1:7699", connection_timeout=1.0)
    try:
        assert instance.ping() is False
    finally:
        instance.close()


def test_query_failure_is_wrapped_without_secrets():
    """异常消息不含 URI、口令、堆栈，且类型为 InfrastructureError 子类。"""
    settings = get_settings()
    password = settings.neo4j_password.get_secret_value()
    instance = Neo4jReadOnlyClient(uri="neo4j://127.0.0.1:7699", connection_timeout=1.0)
    try:
        with pytest.raises(ServiceUnavailableError) as excinfo:
            instance.query("RETURN 1 AS ok")
        message = str(excinfo.value)
        assert password not in message
        assert "7699" not in message
        assert "Traceback" not in message
        assert excinfo.value.code == "SERVICE_UNAVAILABLE"
    finally:
        instance.close()

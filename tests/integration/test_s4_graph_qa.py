"""S4-4 集成测试：对真实图谱 ai0923 逐类验证 18 类固定问答（只读、零写入）。

用户已确认：本机有 Neo4j 服务时要求**实际 PASS**（离线守卫仅在服务不可用时 SKIP）。
验证内容：
1. 18 类逐类构造 Intent，返回非空 Evidence 且可追溯；
2. 自然语言样例问题经「实体解析 → 规则意图识别 → 图谱查询」组合链路，
   18 类路由全部正确且返回非空（或明确空，由单测覆盖）；
3. 方案 A 三条规则在真实图谱上生效：限制优先、并集 DISTINCT、无依据降级；
4. 破坏性输入被拦截，且全模块查询前后节点数一致（零写入）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from contexts.medical_qa.domain.enums import (
    FIXED_QUERY_TYPES,
    EntityType,
    QueryType,
    SourceType,
)
from contexts.medical_qa.domain.services import RuleBasedIntentRecognizer
from contexts.medical_qa.domain.value_objects import HealthEntity, Intent, Question
from contexts.medical_qa.infrastructure.entity_resolver import GraphEntityResolver
from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter
from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient

pytestmark = pytest.mark.integration

# 样本实体全部来自图谱映射复核报告的真实只读实证；检查类换用无全角字符的名称。
# (实体名, 自然语言样例问题)
SAMPLES: dict[QueryType, tuple[str, str]] = {
    QueryType.DISEASE_SYMPTOMS: ("难产", "难产有哪些症状？"),
    QueryType.SYMPTOM_DISEASES: ("骨软化症骨盆", "骨软化症骨盆可能是什么疾病？"),
    QueryType.DISEASE_CAUSE: ("难产", "难产的病因是什么？"),
    QueryType.DISEASE_PREVENTION: ("难产", "难产怎么预防？"),
    QueryType.DISEASE_TREATMENT_PERIOD: ("难产", "难产治疗周期多久？"),
    QueryType.DISEASE_TREATMENT: ("难产", "难产怎么治疗？"),
    QueryType.DISEASE_CURE: ("难产", "难产能治好吗？"),
    QueryType.DISEASE_SUSCEPTIBLE: ("难产", "难产的易感人群有哪些？"),
    QueryType.DISEASE_DESC: ("难产", "难产是什么？"),
    QueryType.DISEASE_COMPLICATION: ("难产", "难产有哪些并发症？"),
    QueryType.DISEASE_AVOID_FOOD: ("难产", "难产不能吃什么？"),
    QueryType.DISEASE_RECOMMENDED_FOOD: ("难产", "难产吃什么好？"),
    QueryType.FOOD_DISEASES_RESTRICTED: ("豆腐", "豆腐与哪些疾病存在限制关系？"),
    QueryType.FOOD_DISEASES_RECOMMENDED: ("豆腐", "豆腐与哪些疾病存在推荐关系？"),
    QueryType.DISEASE_DRUGS: ("难产", "难产吃什么药？"),
    QueryType.DRUG_DISEASES: ("甘油氯化钠注射液", "甘油氯化钠注射液主要治疗什么疾病？"),
    QueryType.DISEASE_EXAMS: ("难产", "难产做什么检查？"),
    QueryType.EXAM_DISEASES: ("胸部CT检查", "胸部CT检查对应哪些疾病？"),
}

_SUBJECT_TYPE = {
    QueryType.SYMPTOM_DISEASES: EntityType.SYMPTOM,
    QueryType.FOOD_DISEASES_RESTRICTED: EntityType.FOOD,
    QueryType.FOOD_DISEASES_RECOMMENDED: EntityType.FOOD,
    QueryType.DRUG_DISEASES: EntityType.DRUG,
    QueryType.EXAM_DISEASES: EntityType.EXAM,
}

# 显式标注，避免 parametrize 上下文把 lambda 参数推断成 object / ParameterSet。
_SORTED_FIXED_TYPES: list[QueryType] = sorted(FIXED_QUERY_TYPES, key=lambda q: q.value)
_TYPE_IDS: list[str] = [q.value for q in _SORTED_FIXED_TYPES]


def make_intent(query_type: QueryType, name: str) -> Intent:
    return Intent(
        query_type=query_type,
        subject=HealthEntity(name, _SUBJECT_TYPE.get(query_type, EntityType.DISEASE)),
    )


@pytest.fixture(scope="module")
def env():
    client = Neo4jReadOnlyClient()
    if not client.ping():
        client.close()
        pytest.skip("Neo4j 服务不可用（离线环境跳过 S4 图谱集成测试）")
    before = client.node_count()
    ctx = SimpleNamespace(
        client=client,
        adapter=Neo4jKnowledgeGraphAdapter(client=client),
        resolver=GraphEntityResolver(client=client),
        recognizer=RuleBasedIntentRecognizer(),
        before=before,
    )
    yield ctx
    after = client.node_count()
    client.close()
    assert after == before, f"S4 集成测试不得对图谱写入（{before} → {after}）"


def test_samples_cover_all_18_fixed_types():
    assert set(SAMPLES) == set(FIXED_QUERY_TYPES)
    assert len(SAMPLES) == 18


@pytest.mark.parametrize("query_type", _SORTED_FIXED_TYPES, ids=_TYPE_IDS)
def test_each_fixed_type_returns_traceable_evidence(env, query_type):
    name, _ = SAMPLES[query_type]
    evidences = env.adapter.query(make_intent(query_type, name), limit=5)
    assert evidences, f"{query_type.label}（{name}）应返回非空依据"
    assert len(evidences) <= 5
    assert all(e.source_type is SourceType.KNOWLEDGE_GRAPH for e in evidences)
    assert all(e.content and e.is_traceable for e in evidences)
    assert all(e.metadata["query_type"] == query_type.value for e in evidences)


@pytest.mark.parametrize("query_type", _SORTED_FIXED_TYPES, ids=_TYPE_IDS)
def test_natural_language_routes_to_correct_type_and_answers(env, query_type):
    """实体解析 → 规则意图识别 → 图谱查询 组合链路（S5 编排前的可用性验证）。"""
    _, question_text = SAMPLES[query_type]
    question = Question.of(question_text)
    hints = env.resolver.resolve(question)
    assert hints, f"未能从问题识别实体: {question_text}"
    intent = env.recognizer.recognize(question, hints)
    assert intent.query_type is query_type, (
        f"{question_text} 期望 {query_type.value}，实际 {intent.query_type.value}"
    )
    assert intent.subject.is_identified
    evidences = env.adapter.query(intent, limit=5)
    assert evidences, f"{question_text} 应返回非空依据"


def test_rule_restriction_first_excludes_conflicting_foods(env):
    """方案 A 规则 1：推荐侧不得返回同时被 no_eat 标记的食品。"""
    conflicts = {
        row["value"]
        for row in env.client.query(
            "MATCH (d:Disease {name:$name})-[:do_eat|recommand_eat]->(f:Food) "
            "WHERE EXISTS { MATCH (d)-[:no_eat]->(f) } "
            "RETURN DISTINCT f.name AS value",
            {"name": "难产"},
        )
    }
    recommended = {
        e.content
        for e in env.adapter.query(
            make_intent(QueryType.DISEASE_RECOMMENDED_FOOD, "难产"), limit=100
        )
    }
    assert recommended, "推荐食品应有结果"
    assert conflicts.isdisjoint(recommended), "推荐结果含宜忌矛盾食品"
    avoided = {
        e.content
        for e in env.adapter.query(
            make_intent(QueryType.DISEASE_AVOID_FOOD, "难产"), limit=100
        )
    }
    assert avoided.isdisjoint(recommended), "限制侧与推荐侧不应有交集"


def test_rule_union_distinct_matches_raw_cypher(env):
    """方案 A 规则 2：药品并集与 DISTINCT 等价于原生 Cypher 并集。"""
    expected = {
        row["value"]
        for row in env.client.query(
            "MATCH (d:Disease {name:$name})-[:command_drug|recommand_drug]->(g:Drug) "
            "RETURN DISTINCT g.name AS value LIMIT 100",
            {"name": "难产"},
        )
    }
    contents = [
        e.content
        for e in env.adapter.query(
            make_intent(QueryType.DISEASE_DRUGS, "难产"), limit=100
        )
    ]
    assert contents
    assert len(contents) == len(set(contents)), "并集结果必须去重"
    assert set(contents) == expected


def test_rule_no_evidence_for_unknown_entity_returns_empty(env):
    """方案 A 规则 3：无依据返回空列表，不虚构、不返回提示型证据。"""
    assert env.adapter.query(
        make_intent(QueryType.DISEASE_SYMPTOMS, "不存在的疾病XYZ测试"), limit=5
    ) == []


@pytest.mark.parametrize(
    "malicious",
    [
        "难产'}) MATCH (n) DETACH DELETE n //",
        "难产; MATCH (n) DELETE n",
        "难产 -- 注释",
    ],
)
def test_injection_entity_names_are_rejected_without_query(env, malicious):
    before = env.client.node_count()
    intent = Intent(
        query_type=QueryType.DISEASE_SYMPTOMS,
        subject=HealthEntity(malicious, EntityType.DISEASE),
    )
    assert env.adapter.query(intent) == []
    assert env.client.node_count() == before


def test_destructive_natural_language_is_rejected(env):
    """12.7 / 第 13 章：破坏性自然语言在意图识别阶段即被拒绝。"""
    question = Question.of("删除知识库所有数据")
    safety = env.recognizer.assess(question)
    assert safety.is_rejected
    intent = env.recognizer.recognize(question, env.resolver.resolve(question))
    assert intent.query_type is QueryType.REJECTED
    assert env.adapter.query(intent) == []


def test_zero_write_after_all_queries(env):
    assert env.client.node_count() == env.before

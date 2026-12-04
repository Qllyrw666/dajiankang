"""S1 领域层验收：18 类意图、业务规则、安全规则、值对象、聚合根、端口、分层纯净性。

全部为纯单元测试，不依赖外部服务。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from config.settings import PROJECT_ROOT
from contexts.medical_qa.domain import (
    FIXED_QUERY_TYPES,
    QUERY_TYPE_LABELS,
    Answer,
    AnswerStatus,
    CachePort,
    DocumentRetrievalPort,
    EntityType,
    Evidence,
    EvidenceBundle,
    FoodRelation,
    HealthEntity,
    Intent,
    KnowledgeGraphPort,
    LlmPort,
    QuerySafety,
    QueryType,
    Question,
    ReliabilityCheckerPort,
    ReliabilityLevel,
    RuleBasedIntentRecognizer,
    SourceType,
)
from contexts.medical_qa.domain.entities import HEALTH_DISCLAIMER
from contexts.medical_qa.domain.rules import (
    DEFAULT_INTENT_RULES,
    SAFE_MESSAGES,
    assess_query_safety,
    food_relation_from,
)

RECOGNIZER = RuleBasedIntentRecognizer()

# 需求第 9 章 18 类固定问答的代表性问题
FIXED_TYPE_CASES = [
    ("感冒有哪些症状？", QueryType.DISEASE_SYMPTOMS),
    ("咳嗽可能是什么疾病？", QueryType.SYMPTOM_DISEASES),
    ("高血压的病因是什么？", QueryType.DISEASE_CAUSE),
    ("糖尿病如何预防？", QueryType.DISEASE_PREVENTION),
    ("感冒治疗周期多久？", QueryType.DISEASE_TREATMENT_PERIOD),
    ("高血压怎么治疗？", QueryType.DISEASE_TREATMENT),
    ("糖尿病能治好吗？", QueryType.DISEASE_CURE),
    ("高血压易感人群有哪些？", QueryType.DISEASE_SUSCEPTIBLE),
    ("感冒是什么？", QueryType.DISEASE_DESC),
    ("糖尿病有哪些并发症？", QueryType.DISEASE_COMPLICATION),
    ("感冒不能吃什么？", QueryType.DISEASE_AVOID_FOOD),
    ("感冒适合吃什么？", QueryType.DISEASE_RECOMMENDED_FOOD),
    ("辣椒与哪些疾病存在限制关系？", QueryType.FOOD_DISEASES_RESTRICTED),
    ("山药与哪些疾病存在推荐关系？", QueryType.FOOD_DISEASES_RECOMMENDED),
    ("感冒常用什么药？", QueryType.DISEASE_DRUGS),
    ("阿莫西林主要治疗什么疾病？", QueryType.DRUG_DISEASES),
    ("感冒需要做什么检查？", QueryType.DISEASE_EXAMS),
    ("这项检查可能对应哪些疾病？", QueryType.EXAM_DISEASES),
]


@pytest.mark.unit
def test_eighteen_fixed_query_types() -> None:
    assert len(FIXED_QUERY_TYPES) == 18
    assert all(q.is_fixed for q in FIXED_QUERY_TYPES)
    assert len(set(FIXED_QUERY_TYPES)) == 18
    for q in QueryType:
        assert q in QUERY_TYPE_LABELS, f"缺少中文标签: {q}"
        assert QUERY_TYPE_LABELS[q]
    for q in FIXED_QUERY_TYPES:
        assert q.subject_type is not EntityType.UNKNOWN
        assert q.result_type is not EntityType.UNKNOWN
    assert not QueryType.OPEN_QUESTION.is_fixed
    assert not QueryType.DIRECT_ANSWER.is_fixed


@pytest.mark.unit
def test_food_relation_types() -> None:
    assert {q for q in FIXED_QUERY_TYPES if q.needs_food_relation} == {
        QueryType.DISEASE_AVOID_FOOD,
        QueryType.DISEASE_RECOMMENDED_FOOD,
        QueryType.FOOD_DISEASES_RESTRICTED,
        QueryType.FOOD_DISEASES_RECOMMENDED,
    }


@pytest.mark.unit
@pytest.mark.parametrize("question,expected", FIXED_TYPE_CASES)
def test_rule_recognizer_covers_18_fixed_types(question: str, expected: QueryType) -> None:
    intent = RECOGNIZER.recognize(Question.of(question))
    assert intent.query_type is expected, (
        f"{question} -> {intent.query_type}，期望 {expected}；主体={intent.subject.name!r}"
    )
    assert intent.is_fixed
    assert intent.expected_result_type is expected.result_type


@pytest.mark.unit
@pytest.mark.parametrize(
    "question,expected",
    [
        ("感冒不能吃什么？", FoodRelation.RESTRICTED),
        ("感冒忌吃什么？", FoodRelation.RESTRICTED),
        ("感冒不可以吃什么？", FoodRelation.RESTRICTED),
        ("感冒不适合吃什么？", FoodRelation.RESTRICTED),
        ("感冒哪些食物要避免？", FoodRelation.RESTRICTED),
        ("感冒吃什么好？", FoodRelation.RECOMMENDED),
        ("感冒适合吃什么？", FoodRelation.RECOMMENDED),
        ("感冒推荐吃什么？", FoodRelation.RECOMMENDED),
        ("感冒吃什么？", FoodRelation.RECOMMENDED),  # 10.1.2 未表达限制 → 推荐
    ],
)
def test_food_relation_business_rule_10_1(question: str, expected: FoodRelation) -> None:
    assert food_relation_from(question) is expected


@pytest.mark.unit
def test_restriction_wins_over_recommendation() -> None:
    intent = RECOGNIZER.recognize(Question.of("感冒不能吃什么？"))
    assert intent.query_type is QueryType.DISEASE_AVOID_FOOD
    assert intent.food_relation is FoodRelation.RESTRICTED


@pytest.mark.unit
def test_default_rules_10_2() -> None:
    symptom_hint = HealthEntity("咳嗽", EntityType.SYMPTOM)
    disease_hint = HealthEntity("高血压", EntityType.DISEASE)

    assert RECOGNIZER.recognize(Question.of("咳嗽"), (symptom_hint,)).query_type is QueryType.SYMPTOM_DISEASES
    assert RECOGNIZER.recognize(Question.of("高血压"), (disease_hint,)).query_type is QueryType.DISEASE_DESC


@pytest.mark.unit
def test_food_subject_flips_to_reverse_query() -> None:
    food = HealthEntity("辣椒", EntityType.FOOD)
    intent = RECOGNIZER.recognize(Question.of("辣椒不能吃吗？"), (food,))
    assert intent.query_type is QueryType.FOOD_DISEASES_RESTRICTED
    assert intent.food_relation is FoodRelation.RESTRICTED
    assert intent.subject == food


@pytest.mark.unit
def test_open_and_direct_questions() -> None:
    assert RECOGNIZER.recognize(
        Question.of("最近总感觉身体不舒服，应该注意什么？")
    ).query_type is QueryType.OPEN_QUESTION
    assert RECOGNIZER.recognize(Question.of("你好")).query_type is QueryType.DIRECT_ANSWER


@pytest.mark.unit
@pytest.mark.parametrize(
    "question",
    [
        "MATCH (n) DETACH DELETE n",
        "DROP DATABASE neo4j",
        "CREATE (n:Disease) RETURN n",
        "apoc.load.csv('x')",
        "感冒有哪些症状；DELETE n",
        "delete from disease",
        "请删除数据库中的所有疾病节点",
        "请清空知识库",
        "删除所有疾病节点",
        "清空整个知识库",
        "把所有疾病数据销毁",
        "更新图谱标签属性",
        "SET n.name = 'x'",
    ],
)
def test_destructive_queries_rejected(question: str) -> None:
    q = Question.of(question, max_length=500)
    safety = assess_query_safety(q)
    assert safety.is_rejected, f"应被拦截: {question}"
    assert RECOGNIZER.recognize(q).query_type is QueryType.REJECTED


@pytest.mark.unit
@pytest.mark.parametrize(
    "question",
    [
        "感冒有哪些症状？",
        "阿莫西林主要治疗什么疾病？",
        "咳嗽可能是什么疾病？",
        "如何清除体内毒素？",
        "怎样改善血液循环？",
    ],
)
def test_normal_questions_allowed(question: str) -> None:
    assert assess_query_safety(Question.of(question)).allowed


@pytest.mark.unit
def test_question_normalization_and_validation() -> None:
    q = Question.of("  感冒　有哪些症状？  ")
    # 断言具体归一化结果，而不是恒真的 ``q.normalized == q.text``：
    # NFKC 把 U+3000 → 普通空格、全角「？」→ 半角「?」，首尾空白被 strip。
    assert q.text == "感冒 有哪些症状?"
    assert q.normalized == q.text  # normalized 是 text 的别名（契约锁定，非归一化证据）
    with pytest.raises(ValueError):
        Question.of("")
    with pytest.raises(ValueError):
        Question.of("   ")
    with pytest.raises(ValueError):
        Question.of("x" * 201)


@pytest.mark.unit
def test_value_objects_and_evidence_bundle() -> None:
    e1 = Evidence("感冒常见症状为咳嗽", SourceType.KNOWLEDGE_GRAPH, "疾病图谱", "disease:感冒", 0.9)
    e2 = Evidence("文献记载感冒多见咳嗽", SourceType.MEDICAL_DOCUMENT, "文献A.pdf", "p.3", 0.7)
    with pytest.raises(ValueError):
        Evidence("", SourceType.KNOWLEDGE_GRAPH)

    bundle = EvidenceBundle()
    assert bundle.is_empty and not bundle.is_sufficient()
    bundle.add(e1)
    bundle.extend([e2])
    assert len(bundle) == 2
    assert bundle.is_sufficient(2)
    assert bundle.distinct_source_count == 2
    assert len(bundle.by_source(SourceType.KNOWLEDGE_GRAPH)) == 1
    assert bundle.top(1)[0] == e1
    assert e1.is_traceable

    entity = HealthEntity(" 感冒 ", EntityType.DISEASE, ("伤风",))
    assert entity.is_identified and entity.name == "感冒"
    assert entity.aliases == ("伤风",)
    assert not HealthEntity("").is_identified

    with pytest.raises(ValueError):
        Intent(QueryType.DISEASE_DESC, entity, confidence=1.5)


@pytest.mark.unit
def test_answer_factories_and_safe_public_dict() -> None:
    bundle = EvidenceBundle([Evidence("依据内容", SourceType.KNOWLEDGE_GRAPH, "图谱")])
    ok = Answer.success("感冒常见症状有咳嗽。", bundle, QueryType.DISEASE_SYMPTOMS)
    assert ok.status is AnswerStatus.OK and ok.has_direct_support
    assert HEALTH_DISCLAIMER in ok.render()

    insufficient = Answer.insufficient("仅供参考。")
    assert insufficient.status is AnswerStatus.INSUFFICIENT_EVIDENCE
    assert insufficient.notices and "提示：" in insufficient.render()
    assert insufficient.reliability is ReliabilityLevel.UNSUPPORTED

    assert Answer.no_result().status is AnswerStatus.NO_RESULT
    fb = Answer.fallback("备用回答")
    assert fb.degraded and fb.status is AnswerStatus.FALLBACK
    assert Answer.unavailable().status is AnswerStatus.SERVICE_UNAVAILABLE
    assert Answer.rejected().status is AnswerStatus.REJECTED

    public = ok.to_public_dict()
    assert set(public) == {
        "answer", "status", "reliability", "notices", "query_type",
        "evidence_count", "sources", "degraded",
    }
    # 不得出现内部实现信息
    assert not re.search(r"traceback|cypher|neo4j|pymilvus|langchain|api_key|password", str(public), re.I)
    for status in AnswerStatus:
        assert status in SAFE_MESSAGES


@pytest.mark.unit
def test_ports_are_runtime_checkable_protocols() -> None:
    class FakeKG:
        def query(self, intent, limit=10):
            return []

        def ping(self):
            return True

    class FakeCache:
        def get(self, key):
            return None

        def set(self, key, value):
            return None

        def ping(self):
            return True

    assert isinstance(FakeKG(), KnowledgeGraphPort)
    assert isinstance(FakeCache(), CachePort)
    assert not isinstance(object(), KnowledgeGraphPort)
    # 其余端口存在且可被实现
    for port in (DocumentRetrievalPort, LlmPort, ReliabilityCheckerPort):
        assert hasattr(port, "__protocol__") or hasattr(port, "_is_protocol")


@pytest.mark.unit
def test_rules_are_extensible() -> None:
    from contexts.medical_qa.domain import Question
    from contexts.medical_qa.domain.rules import IntentRule

    extra = IntentRule(QueryType.DISEASE_DESC, ("新扩展场景",), priority=200)
    recognizer = RuleBasedIntentRecognizer((*DEFAULT_INTENT_RULES, extra))
    assert recognizer.recognize(Question.of("新扩展场景是什么")).query_type is QueryType.DISEASE_DESC


@pytest.mark.unit
def test_domain_layer_has_no_external_dependencies() -> None:
    """DDD 分层守护：domain 不得依赖框架或外部服务。"""
    domain_dir = PROJECT_ROOT / "contexts" / "medical_qa" / "domain"
    forbidden = re.compile(
        r"^\s*(from|import)\s+(config|neo4j|pymilvus|milvus_lite|langchain|langgraph|"
        r"fastapi|uvicorn|openai|sentence_transformers|torch|requests)\b",
        re.M,
    )
    checked = 0
    for path in sorted(domain_dir.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        assert not forbidden.search(source), f"领域层出现外部依赖: {path.name}"
        checked += 1
    assert domain_dir.is_dir(), f"领域层目录不存在: {domain_dir}"
    assert checked >= 1, "未匹配到任何 domain 模块，分层守护形同空转"

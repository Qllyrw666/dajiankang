"""S4-1 单元测试：18 类只读参数化 Cypher 模板（白名单 + 三条规则）。

纯内存，不连接 Neo4j；只读校验只调用 ``assert_read_only`` 纯函数。
"""

from __future__ import annotations

import pytest

from contexts.medical_qa.domain.enums import FIXED_QUERY_TYPES, QueryType
from contexts.medical_qa.infrastructure.cypher_templates import (
    CYPHER_TEMPLATES,
    FIXED_TEMPLATE_TYPES,
    CypherTemplate,
    template_for,
)
from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient

pytestmark = pytest.mark.unit

# 显式标注类型：避免 pytest.mark.parametrize 的上下文推断把 lambda 参数
# 推成 ParameterSet | object，导致 q.value 被误报。（仅为静态类型服务）
_SORTED_FIXED_TYPES: list[QueryType] = sorted(FIXED_QUERY_TYPES, key=lambda q: q.value)

# 真实图谱里的实体名，用于证明模板中绝不硬编码/拼接用户输入
_REAL_ENTITY_NAMES = (
    "难产", "骨软化症骨盆", "豆腐", "甘油氯化钠注射液",
    "血管性血友病因子抗原", "感冒", "甲钴胺注射液",
)


def test_templates_cover_exactly_18_fixed_types():
    assert len(FIXED_QUERY_TYPES) == 18
    assert FIXED_TEMPLATE_TYPES == FIXED_QUERY_TYPES
    assert set(CYPHER_TEMPLATES) == set(FIXED_QUERY_TYPES)
    assert all(isinstance(t, CypherTemplate) for t in CYPHER_TEMPLATES.values())


@pytest.mark.parametrize("query_type", _SORTED_FIXED_TYPES)
def test_every_template_is_readonly_and_parameterized(query_type):
    t = CYPHER_TEMPLATES[query_type]
    cypher = t.cypher
    assert cypher.strip(), f"{query_type} 模板为空"
    # 只读守护（纯函数，不发请求）
    Neo4jReadOnlyClient.assert_read_only(cypher)
    # 唯一用户输入入口：实体名 + 上限，各出现恰好一次
    assert cypher.count("$name") == 1, f"{query_type} 必须参数化实体名"
    assert cypher.count("$limit") == 1, f"{query_type} 必须参数化上限"
    assert t.parameter_names == ("name", "limit")
    # 统一返回列与 DISTINCT（P4 重名去重）
    assert "RETURN DISTINCT" in cypher
    assert "AS value" in cypher
    assert "LIMIT $limit" in cypher
    # 不得把任何真实实体名硬编码进模板
    for name in _REAL_ENTITY_NAMES:
        assert name not in cypher, f"{query_type} 模板不得硬编码实体名 {name}"
    # 不得出现字符串拼接痕迹
    for token in (" + ", "%s", "' +", '" +', "f\"MATCH", "f'MATCH"):
        assert token not in cypher, f"{query_type} 疑似拼接用户输入"


def test_templates_are_immutable_constants():
    """模板是常量：不随实体名变化，杜绝注入面。"""
    t = template_for(QueryType.DISEASE_SYMPTOMS)
    assert t is not None
    before = t.cypher
    malicious = "难产'}) MATCH (n) DETACH DELETE n //"
    # 模板对象不接受实体名，调用方只能把它作为参数传入
    assert not hasattr(t, "name")
    assert template_for(QueryType.DISEASE_SYMPTOMS) is t
    assert t.cypher == before
    assert malicious not in t.cypher
    with pytest.raises(Exception):
        t.cypher = "CREATE (n) RETURN n"  # type: ignore[misc]  # frozen dataclass


def test_rule_restriction_first_on_recommendation_side():
    """方案 A 规则 1：推荐侧必须排除同时被 no_eat 标记的食品。"""
    expected = {"WHERE NOT EXISTS", "no_eat"}
    for qt in (
        QueryType.DISEASE_RECOMMENDED_FOOD,
        QueryType.FOOD_DISEASES_RECOMMENDED,
    ):
        cypher = CYPHER_TEMPLATES[qt].cypher
        assert "do_eat|recommand_eat" in cypher
        for token in expected:
            assert token in cypher, f"{qt} 缺少限制优先片段 {token}"


def test_rule_restriction_side_uses_only_no_eat():
    """方案 A 规则 1：限制侧只用 no_eat，不混入推荐关系。"""
    for qt in (
        QueryType.DISEASE_AVOID_FOOD,
        QueryType.FOOD_DISEASES_RESTRICTED,
    ):
        cypher = CYPHER_TEMPLATES[qt].cypher
        assert "no_eat" in cypher
        assert "do_eat" not in cypher
        assert "recommand_eat" not in cypher
        assert "NOT EXISTS" not in cypher


def test_rule_union_distinct_for_drugs_and_recommended_food():
    """方案 A 规则 2：药品/食品推荐并集 + 全模板 DISTINCT。"""
    for qt in (
        QueryType.DISEASE_DRUGS,
        QueryType.DRUG_DISEASES,
    ):
        assert "command_drug|recommand_drug" in CYPHER_TEMPLATES[qt].cypher
    for qt in (
        QueryType.DISEASE_RECOMMENDED_FOOD,
        QueryType.FOOD_DISEASES_RECOMMENDED,
    ):
        assert "do_eat|recommand_eat" in CYPHER_TEMPLATES[qt].cypher
    assert all("RETURN DISTINCT" in t.cypher for t in CYPHER_TEMPLATES.values())


def test_rule_no_script_injection_and_raw_relation_spelling():
    """关系名保留库中原始拼写；不得出现 drugs_of（它是 Drug→Producer）。"""
    joined = "\n".join(t.cypher for t in CYPHER_TEMPLATES.values())
    assert "acompany_with" in joined
    assert "recommand_drug" in joined
    assert "recommand_eat" in joined
    assert "command_drug" in joined
    assert "drugs_of" not in joined, "药品—疾病不得误用厂商关系"


def test_property_templates_use_whitelisted_columns():
    """属性类 locator 必须是 Disease 白名单属性，且主体标签为 Disease。"""
    allowed = {
        "cause", "prevent", "cure_lasttime", "cure_way",
        "cure_prob", "easy_get", "desc",
    }
    prop_qt = {
        QueryType.DISEASE_CAUSE, QueryType.DISEASE_PREVENTION,
        QueryType.DISEASE_TREATMENT_PERIOD, QueryType.DISEASE_TREATMENT,
        QueryType.DISEASE_CURE, QueryType.DISEASE_SUSCEPTIBLE,
        QueryType.DISEASE_DESC,
    }
    for qt in prop_qt:
        t = CYPHER_TEMPLATES[qt]
        assert t.locator in allowed
        assert t.subject_label == "Disease"
        assert f"d.{t.locator} AS value" in t.cypher
    assert len(prop_qt) == 7


def test_subject_labels_for_reverse_queries():
    """反向查询的主体标签须对齐 subject_type，供实体解析器使用。"""
    expected = {
        QueryType.SYMPTOM_DISEASES: "Symptom",
        QueryType.FOOD_DISEASES_RESTRICTED: "Food",
        QueryType.FOOD_DISEASES_RECOMMENDED: "Food",
        QueryType.DRUG_DISEASES: "Drug",
        QueryType.EXAM_DISEASES: "Check",
    }
    for qt, label in expected.items():
        assert CYPHER_TEMPLATES[qt].subject_label == label
    assert all(
        CYPHER_TEMPLATES[qt].subject_label == "Disease"
        for qt in FIXED_QUERY_TYPES - set(expected)
    )


@pytest.mark.parametrize(
    "query_type",
    [
        QueryType.OPEN_QUESTION,
        QueryType.DIRECT_ANSWER,
        QueryType.REJECTED,
        QueryType.UNKNOWN,
    ],
)
def test_non_fixed_types_have_no_template(query_type):
    """白名单：非 18 类固定问答一律不生成 Cypher。"""
    assert template_for(query_type) is None

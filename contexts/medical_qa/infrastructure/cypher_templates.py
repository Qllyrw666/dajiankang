"""S4：18 类固定问答的只读参数化 Cypher 模板（白名单）。

安全约束（需求第 13 章 / 开发计划 §五）：
- 模板全部为**常量文本**，实体名与上限只通过 ``$name`` / ``$limit`` 参数传入，
  绝不把用户输入拼接进 Cypher；属性名只取自 ``_DISEASE_PROPERTIES`` 白名单常量；
- 只以 ``QueryType`` 枚举作为白名单键，不接受任意 Cypher 字符串；
- 全部经 ``Neo4jReadOnlyClient.assert_read_only()`` 与 ``READ_ACCESS`` 只读会话执行；
- 方案 A 三条规则内建在模板层：
  1. **限制优先**（10.1）：推荐侧 ``do_eat ∪ recommand_eat`` 必须排除同时被 ``no_eat``
     标记的食品，消除 201 对宜忌矛盾；限制侧只用 ``no_eat``；
  2. **并集 DISTINCT**：药品 ``command_drug|recommand_drug``（重叠 98.2%）、
     食品推荐 ``do_eat|recommand_eat``（语义不同、零重叠）均取并集，且全部
     ``RETURN DISTINCT``（顺带解决「胎膜早破」重名节点）；
  3. **无依据降级**（10.3）：空结果由上层返回空 Evidence 列表，模板层不编造任何内容。

关系名一律保留库中原始拼写（``acompany_with`` / ``recommand_*`` / ``command_drug``）。
"""

from __future__ import annotations

from dataclasses import dataclass

from contexts.medical_qa.domain.enums import FIXED_QUERY_TYPES, QueryType

__all__ = [
    "CypherTemplate",
    "CYPHER_TEMPLATES",
    "FIXED_TEMPLATE_TYPES",
    "template_for",
]


@dataclass(frozen=True)
class CypherTemplate:
    """一条白名单查询模板。

    ``cypher`` 为常量；``locator`` 是证据定位信息（关系名或 Disease 属性名）；
    ``subject_label`` 是主体节点标签，用于实体解析与来源标注。
    """

    query_type: QueryType
    cypher: str
    locator: str
    subject_label: str
    description: str = ""

    @property
    def parameter_names(self) -> tuple[str, ...]:
        """本模板唯一接受的两个参数：实体名与返回上限。"""
        return ("name", "limit")


# --- 属性类（第 3~9 类）：属性名白名单，绝不来自用户输入 ---
_DISEASE_PROPERTIES: dict[QueryType, tuple[str, str]] = {
    QueryType.DISEASE_CAUSE: ("cause", "疾病—病因"),
    QueryType.DISEASE_PREVENTION: ("prevent", "疾病—预防"),
    QueryType.DISEASE_TREATMENT_PERIOD: ("cure_lasttime", "疾病—治疗周期"),
    QueryType.DISEASE_TREATMENT: ("cure_way", "疾病—治疗方式（list 属性）"),
    QueryType.DISEASE_CURE: ("cure_prob", "疾病—治愈相关"),
    QueryType.DISEASE_SUSCEPTIBLE: ("easy_get", "疾病—易感人群"),
    QueryType.DISEASE_DESC: ("desc", "疾病—描述"),
}


def _property_cypher(prop: str) -> str:
    """属性类共用模板；``prop`` 仅由 ``_DISEASE_PROPERTIES`` 提供。"""
    return (
        "MATCH (d:Disease {name: $name}) "
        f"RETURN DISTINCT d.{prop} AS value "
        "LIMIT $limit"
    )


# --- 关系类（第 1、2、10~18 类）---
# (cypher, locator, subject_label, description)
_RELATION_SPECS: dict[QueryType, tuple[str, str, str, str]] = {
    QueryType.DISEASE_SYMPTOMS: (
        "MATCH (d:Disease {name: $name})-[:has_symptom]->(s:Symptom) "
        "RETURN DISTINCT s.name AS value LIMIT $limit",
        "has_symptom", "Disease", "疾病—症状",
    ),
    QueryType.SYMPTOM_DISEASES: (
        "MATCH (d:Disease)-[:has_symptom]->(s:Symptom {name: $name}) "
        "RETURN DISTINCT d.name AS value LIMIT $limit",
        "has_symptom", "Symptom", "症状—疾病（反向）",
    ),
    QueryType.DISEASE_COMPLICATION: (
        "MATCH (d:Disease {name: $name})-[:acompany_with]->(c:Disease) "
        "RETURN DISTINCT c.name AS value LIMIT $limit",
        "acompany_with", "Disease", "疾病—并发症",
    ),
    QueryType.DISEASE_AVOID_FOOD: (
        "MATCH (d:Disease {name: $name})-[:no_eat]->(f:Food) "
        "RETURN DISTINCT f.name AS value LIMIT $limit",
        "no_eat", "Disease", "疾病—忌吃食品（限制侧）",
    ),
    # 限制优先：推荐侧排除同时被标 no_eat 的食品
    QueryType.DISEASE_RECOMMENDED_FOOD: (
        "MATCH (d:Disease {name: $name})-[:do_eat|recommand_eat]->(f:Food) "
        "WHERE NOT EXISTS { MATCH (d)-[:no_eat]->(f) } "
        "RETURN DISTINCT f.name AS value LIMIT $limit",
        "do_eat|recommand_eat", "Disease", "疾病—宜吃食品（并集、限制优先）",
    ),
    QueryType.FOOD_DISEASES_RESTRICTED: (
        "MATCH (d:Disease)-[:no_eat]->(f:Food {name: $name}) "
        "RETURN DISTINCT d.name AS value LIMIT $limit",
        "no_eat", "Food", "食品—疾病（限制关系，反向）",
    ),
    QueryType.FOOD_DISEASES_RECOMMENDED: (
        "MATCH (d:Disease)-[:do_eat|recommand_eat]->(f:Food {name: $name}) "
        "WHERE NOT EXISTS { MATCH (d)-[:no_eat]->(f) } "
        "RETURN DISTINCT d.name AS value LIMIT $limit",
        "do_eat|recommand_eat", "Food", "食品—疾病（推荐关系，并集、限制优先）",
    ),
    # 药品两种关系重叠 98.2%，必须 DISTINCT
    QueryType.DISEASE_DRUGS: (
        "MATCH (d:Disease {name: $name})-[:command_drug|recommand_drug]->(g:Drug) "
        "RETURN DISTINCT g.name AS value LIMIT $limit",
        "command_drug|recommand_drug", "Disease", "疾病—药品（并集 DISTINCT）",
    ),
    QueryType.DRUG_DISEASES: (
        "MATCH (d:Disease)-[:command_drug|recommand_drug]->(g:Drug {name: $name}) "
        "RETURN DISTINCT d.name AS value LIMIT $limit",
        "command_drug|recommand_drug", "Drug", "药品—疾病（并集 DISTINCT，反向）",
    ),
    QueryType.DISEASE_EXAMS: (
        "MATCH (d:Disease {name: $name})-[:need_check]->(k:Check) "
        "RETURN DISTINCT k.name AS value LIMIT $limit",
        "need_check", "Disease", "疾病—检查",
    ),
    QueryType.EXAM_DISEASES: (
        "MATCH (d:Disease)-[:need_check]->(k:Check {name: $name}) "
        "RETURN DISTINCT d.name AS value LIMIT $limit",
        "need_check", "Check", "检查—疾病（反向）",
    ),
}


def _build_templates() -> dict[QueryType, CypherTemplate]:
    templates: dict[QueryType, CypherTemplate] = {}
    for qt, (prop, desc) in _DISEASE_PROPERTIES.items():
        templates[qt] = CypherTemplate(
            query_type=qt,
            cypher=_property_cypher(prop),
            locator=prop,
            subject_label="Disease",
            description=desc,
        )
    for qt, (cypher, locator, label, desc) in _RELATION_SPECS.items():
        templates[qt] = CypherTemplate(
            query_type=qt,
            cypher=cypher,
            locator=locator,
            subject_label=label,
            description=desc,
        )
    return templates


CYPHER_TEMPLATES: dict[QueryType, CypherTemplate] = _build_templates()
FIXED_TEMPLATE_TYPES: frozenset[QueryType] = frozenset(CYPHER_TEMPLATES)

# 模块级完整性守护：18 类必须恰好齐全，不多不少（NFR-MNT-01）
# 用 raise 而不是 assert：``python -O`` 会移除 assert，守护不能随优化等级消失（L-8）
if FIXED_TEMPLATE_TYPES != FIXED_QUERY_TYPES:
    raise RuntimeError("Cypher 模板必须覆盖且仅覆盖 18 类固定问答")
if not all(t.parameter_names == ("name", "limit") for t in CYPHER_TEMPLATES.values()):
    raise RuntimeError("Cypher 模板参数必须恰好是 (name, limit)")


def template_for(query_type: QueryType) -> CypherTemplate | None:
    """白名单查表；非固定问答类型返回 None（由上层拒绝，不生成任何 Cypher）。"""
    return CYPHER_TEMPLATES.get(query_type)

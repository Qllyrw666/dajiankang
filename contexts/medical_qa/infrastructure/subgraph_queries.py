"""S4+：实体子图查询模板（v5 批次 2，白名单常量）。

与 ``cypher_templates.py`` 的关系：
- 那个模块是**18 类固定问答契约层**，模块级守护要求"恰好 18 条"，不能加第 19 条；
- 本模块是**增强层**：按「主体标签 × 关系 × 方向」预生成常量模板，供
  ``Neo4jKnowledgeGraphAdapter.query_subgraph`` 使用，不参与 18 类守护。

安全：
- 标签、关系名全部来自本模块常量，用户输入只作为 ``$name`` / ``$names`` 参数；
- 属性名只取自 ``domain.facets.DISEASE_PROPERTIES`` 白名单；
- 模板用 ``@TOKEN@`` 占位、由常量替换，不接受任何外部片段。

启动守护（模块导入即校验）：
- ``FACET_RELATIONS`` 里出现的每个关系必须有至少一个方向模板；
- 每个模板的关系名都必须登记在 ``domain.facets.RELATIONS``；
- 任一缺失 → 导入即 raise。"facet 拼错静默返空"是"只修一半"的复发形态，
  必须变成启动失败。
"""

from __future__ import annotations

from contexts.medical_qa.domain.facets import (
    DISEASE_PROPERTIES,
    FACET_RELATIONS,
    RELATIONS,
)

__all__ = [
    "SUBJECT_LABELS",
    "HOP_OUT",
    "HOP_IN",
    "PROPERTY_CYPHER",
    "CANDIDATE_CYPHER",
    "COVERAGE_CYPHER",
    "PROFILE_CYPHER",
    "RELATION_LIST_CYPHER",
    "RELATION_PREDICATES",
]

#: 实体类型值 → 图谱标签（只覆盖 5 类主体；Department / Producer 不作查询主体）
SUBJECT_LABELS: dict[str, str] = {
    "disease": "Disease",
    "symptom": "Symptom",
    "drug": "Drug",
    "food": "Food",
    "exam": "Check",
}

#: 关系 → (目标标签, 出边谓词, 入边谓词)
RELATION_PREDICATES: dict[str, tuple[str, str, str]] = {
    "has_symptom": ("Symptom", "常见症状", "可能相关疾病"),
    "acompany_with": ("Disease", "可能并发症", "可能并发症"),
    "command_drug": ("Drug", "常用药物", "相关疾病"),
    "recommand_drug": ("Drug", "推荐药物", "相关疾病"),
    "do_eat": ("Food", "适宜食物", "适宜该食物的疾病"),
    "recommand_eat": ("Food", "推荐食物", "推荐该食物的疾病"),
    "no_eat": ("Food", "应避免食物", "忌食该食物的疾病"),
    "need_check": ("Check", "常用检查", "需要该检查的疾病"),
    "belongs_to": ("Department", "就诊科室", "相关科室"),
    "drugs_of": ("Producer", "生产厂商", "相关药品"),
}

#: 每个主体标签允许的**出边**关系（显式声明，绝不按"标签碰巧命中"生成）
_OUT_BY_LABEL: dict[str, tuple[str, ...]] = {
    "Disease": (
        "has_symptom", "acompany_with", "command_drug", "recommand_drug",
        "do_eat", "recommand_eat", "no_eat", "need_check", "belongs_to",
    ),
    "Drug": ("drugs_of",),
    "Symptom": (),
    "Food": (),
    "Check": (),
}

#: 每个主体标签允许的**入边**关系
_IN_BY_LABEL: dict[str, tuple[str, ...]] = {
    "Symptom": ("has_symptom",),
    "Food": ("no_eat", "do_eat", "recommand_eat"),
    "Check": ("need_check",),
    "Drug": ("command_drug", "recommand_drug"),
    "Disease": ("acompany_with",),
}

_OUT_TEMPLATE = (
    "MATCH (n:@SL@ {name:$name})-[r:@REL@]->(m:@TL@) "
    "WHERE m.name IS NOT NULL RETURN DISTINCT m.name AS value LIMIT $limit"
)
_IN_TEMPLATE = (
    "MATCH (m:@TL@)-[r:@REL@]->(n:@SL@ {name:$name}) "
    "WHERE m.name IS NOT NULL RETURN DISTINCT m.name AS value LIMIT $limit"
)


def _render(template: str, label: str, relation: str, target: str) -> str:
    return (
        template.replace("@SL@", label)
        .replace("@REL@", relation)
        .replace("@TL@", target)
    )


HOP_OUT: dict[tuple[str, str], str] = {
    (label, rel): _render(_OUT_TEMPLATE, label, rel, RELATION_PREDICATES[rel][0])
    for label, rels in _OUT_BY_LABEL.items()
    for rel in rels
}
HOP_IN: dict[tuple[str, str], str] = {
    (label, rel): _render(_IN_TEMPLATE, label, rel, "Disease")
    for label, rels in _IN_BY_LABEL.items()
    for rel in rels
}

#: Disease 属性模板（属性名只取白名单）
_ATTRS: tuple[str, ...] = tuple(sorted(DISEASE_PROPERTIES))
PROPERTY_CYPHER: dict[str, str] = {
    prop: f"MATCH (d:Disease {{name:$name}}) RETURN d.{prop} AS value LIMIT $limit"
    for prop in _ATTRS
}

#: 症状 → 疾病候选（多症状聚合；name 兜底保证同分可复现）
CANDIDATE_CYPHER = (
    "MATCH (d:Disease)-[:has_symptom]->(s:Symptom) "
    "WHERE s.name IN $names "
    "RETURN d.name AS disease, count(DISTINCT s) AS hit "
    "ORDER BY hit DESC, disease ASC LIMIT $limit"
)

#: 批量取"条目完整度"：用 size(pattern comprehension)，兼容 Neo4j 4.x/5.x
COVERAGE_CYPHER = (
    "UNWIND $names AS n "
    "MATCH (d:Disease {name:n}) "
    "RETURN d.name AS disease, "
    "size([(d)-[:has_symptom]->(:Symptom) | 1]) AS coverage"
)

#: 批量取 Disease 属性（列固定）
_PROFILE_COLUMNS = ", ".join(f"d.{prop} AS {prop}" for prop in _ATTRS)
PROFILE_CYPHER = (
    "UNWIND $names AS n "
    "MATCH (d:Disease {name:n}) "
    f"RETURN n AS disease, {_PROFILE_COLUMNS}"
)

#: 批量取某关系的目标名列表（每病最多 $cap 条）
RELATION_LIST_CYPHER: dict[str, str] = {
    rel: (
        "UNWIND $names AS n "
        f"MATCH (d:Disease {{name:n}})-[:{rel}]->(x:{target}) "
        "WHERE x.name IS NOT NULL "
        "RETURN n AS disease, collect(DISTINCT x.name)[0..$cap] AS items"
    )
    for rel, (target, _, _) in RELATION_PREDICATES.items()
    if rel in ("has_symptom", "command_drug", "recommand_drug",
               "do_eat", "recommand_eat", "no_eat", "need_check")
}


def _guard() -> None:
    """导入即校验：facet 关系集合 ⊆ 模板关系集合，且每个关系都有方向模板。"""
    facet_relations = {rel for rels in FACET_RELATIONS.values() for rel in rels}
    unknown = facet_relations - RELATIONS
    if unknown:
        raise RuntimeError(f"facet 引用了未登记的关系: {sorted(unknown)}")
    templated = {rel for _, rel in (*HOP_OUT, *HOP_IN)}
    missing = {rel for rel in facet_relations if rel not in templated}
    if missing:
        raise RuntimeError(f"关系缺少子图模板: {sorted(missing)}")


_guard()

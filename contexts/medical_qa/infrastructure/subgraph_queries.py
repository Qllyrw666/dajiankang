"""S4+：实体子图查询模板（v6：由 ``domain.relations`` 目录派生，白名单常量）。

与 ``cypher_templates.py`` 的关系：
- 那个模块是**18 类固定问答契约层**，模块级守护要求"恰好 18 条"，不能加第 19 条；
- 本模块是**增强层**：按「主体标签 × 关系 × 方向」预生成常量模板，供
  ``Neo4jKnowledgeGraphAdapter.query_subgraph`` 使用，不参与 18 类守护。

v6 变更：关系的出入边、目标标签、谓词不再在本模块手写，全部来自
``domain.relations.RELATION_CATALOG``——原来一处关系语义要抄四遍，抄漏一处
就是"某个面永远查不到"（``belongs_to`` 入边、``drugs_of`` 自指都吃过这个亏）。
``quality="data_gap"`` 的关系（``drugs_of``）**不生成任何模板**：库内 251 条边
两端同名，一旦被邻域兜底取到就会输出「X 的生产厂商是 X」。

安全：
- 标签、关系名全部来自常量目录，用户输入只作为 ``$name`` / ``$names`` 参数；
- 属性名只取自 ``domain.facets.DISEASE_PROPERTIES`` 白名单；
- 模板用 ``@TOKEN@`` 占位、由常量替换，不接受任何外部片段。

启动守护（模块导入即校验）：
- ``FACET_RELATIONS`` 里出现的每个关系必须登记在目录里；
- 每个**可用**关系必须有至少一个方向模板；数据缺口关系不得有模板；
- 任一违反 → 导入即 raise。"facet 拼错静默返空"是"只修一半"的复发形态，
  必须变成启动失败。
"""

from __future__ import annotations

from contexts.medical_qa.domain.facets import DISEASE_PROPERTIES, FACET_RELATIONS
from contexts.medical_qa.domain.relations import (
    IN_EDGES,
    OUT_EDGES,
    RELATION_CATALOG,
    RELATIONS,
    SUBJECT_LABELS,
)

__all__ = [
    "SUBJECT_LABELS",
    "HOP_OUT",
    "HOP_IN",
    "OUT_EDGES",
    "IN_EDGES",
    "PROPERTY_CYPHER",
    "CANDIDATE_CYPHER",
    "COVERAGE_CYPHER",
    "PROFILE_CYPHER",
    "RELATION_LIST_CYPHER",
    "RELATION_PREDICATES",
]

#: 关系 → (目标标签, 正向中文谓词)。正向谓词在出边用作「主体 谓词 宾语」，
#: 在入边用作「宾语 谓词 主体」——同一谓词换序即语义正确，不再手写入边谓词。
RELATION_PREDICATES: dict[str, tuple[str, str]] = {
    key: (spec.to_label, spec.label) for key, spec in RELATION_CATALOG.items()
}

_OUT_TEMPLATE = (
    "MATCH (n:@SL@ {name:$name})-[r:@REL@]->(m:@TL@) "
    "WHERE m.name IS NOT NULL RETURN DISTINCT m.name AS value LIMIT $limit"
)
#: 入边模板**一条 Cypher 同时返回总数与首页**：反向问题（科室→疾病）要能说
#: 「共 328 种，列出前 12 种」。分开查会多一次往返，且两次结果可能不一致。
_IN_TEMPLATE = (
    "MATCH (m:@TL@)-[r:@REL@]->(n:@SL@ {name:$name}) "
    "WHERE m.name IS NOT NULL "
    "WITH collect(DISTINCT m.name) AS xs "
    "RETURN size(xs) AS total, xs[0..$limit] AS items"
)


def _render(template: str, label: str, relation: str, target: str) -> str:
    return (
        template.replace("@SL@", label)
        .replace("@REL@", relation)
        .replace("@TL@", target)
    )


HOP_OUT: dict[tuple[str, str], str] = {
    (label, rel): _render(_OUT_TEMPLATE, label, rel, RELATION_PREDICATES[rel][0])
    for label, rels in OUT_EDGES.items()
    for rel in rels
}
HOP_IN: dict[tuple[str, str], str] = {
    (label, rel): _render(_IN_TEMPLATE, label, rel, "Disease")
    for label, rels in IN_EDGES.items()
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
_LIST_RELATIONS: tuple[str, ...] = (
    "has_symptom", "command_drug", "recommand_drug",
    "do_eat", "recommand_eat", "no_eat", "need_check",
)
RELATION_LIST_CYPHER: dict[str, str] = {
    rel: (
        "UNWIND $names AS n "
        f"MATCH (d:Disease {{name:n}})-[:{rel}]->(x:{RELATION_PREDICATES[rel][0]}) "
        "WHERE x.name IS NOT NULL "
        "RETURN n AS disease, collect(DISTINCT x.name)[0..$cap] AS items"
    )
    for rel in _LIST_RELATIONS
    if rel in RELATION_PREDICATES
}


def _guard() -> None:
    """导入即校验：facet 关系 ⊆ 目录，且可用关系都有模板、缺口关系都没有模板。"""
    facet_relations = {rel for rels in FACET_RELATIONS.values() for rel in rels}
    unknown = facet_relations - RELATIONS
    if unknown:
        raise RuntimeError(f"facet 引用了未登记的关系: {sorted(unknown)}")

    templated = {rel for _, rel in (*HOP_OUT, *HOP_IN)}
    usable = {rel for rel in facet_relations if RELATION_CATALOG[rel].is_usable}
    missing = usable - templated
    if missing:
        raise RuntimeError(f"关系缺少子图模板: {sorted(missing)}")

    leaked = {rel for rel in facet_relations if not RELATION_CATALOG[rel].is_usable} & templated
    if leaked:
        raise RuntimeError(f"数据缺口关系不应生成模板: {sorted(leaked)}")


_guard()

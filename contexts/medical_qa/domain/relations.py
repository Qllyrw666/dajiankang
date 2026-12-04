"""领域常量：图谱关系目录（**唯一真源**）。

为什么要有这个模块（v6）：关系语义原本散在四处——``facets.RELATIONS`` /
``facets.FACET_RELATIONS``、``infrastructure/subgraph_queries`` 的谓词与出入边表、
``infrastructure/knowledge_graph._RELATION_FACETS``、``domain.evidence_labels``。
每加一处新用途就再抄一遍，慢慢漂移。本模块把「一条关系是什么」集中声明一次，
其余表全部**由它派生**（派生点集中在各模块顶部，并由单测断言零漂移）。

字段含义：
- ``label``：正向中文谓词。证据句在**出边**用 ``主体 label 宾语``，
  在**入边**用 ``宾语 label 主体``（同一谓词换个顺序即语义正确：
  「感冒 就诊科室 心内科」/「感冒 常见症状 发热」）。
- ``evidence_label``：依据面板上的短标签（``locator_label``），与谓词分开是
  历史契约（F3 用例锁 ``no_eat → 忌吃``、``has_symptom → 症状``）。
- ``facet``：问答信息面；``facet_of_relation`` 与 ``FACET_RELATIONS`` 均由此派生。
- ``quality``：``data_gap`` 表示库内数据不可用，**不生成查询模板**，
  避免「X 的生产厂商是 X」这类事实被检索出来（``drugs_of`` 251 条两端同名）。

分层：纯常量，不 import 任何 infrastructure。
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "QUALITY_OK",
    "QUALITY_DATA_GAP",
    "RelationSpec",
    "RELATION_CATALOG",
    "RELATIONS",
    "OUT_EDGES",
    "IN_EDGES",
    "RELATION_LABELS",
    "RELATION_PREDICATES",
    "FACET_RELATIONS",
    "FACET_OF_RELATION",
    "NODE_LABELS",
    "SUBJECT_LABELS",
    "SUBJECT_LABEL_ORDER",
    "ENTITY_TYPE_BY_LABEL",
]

QUALITY_OK = "ok"
#: 数据缺口：关系与节点都在，但两端同名/覆盖率极低，检索出来只会误导用户。
QUALITY_DATA_GAP = "data_gap"


@dataclass(frozen=True)
class RelationSpec:
    """一条图谱关系的完整声明。"""

    key: str
    label: str
    evidence_label: str
    facet: str
    from_label: str
    to_label: str
    quality: str = QUALITY_OK

    @property
    def is_usable(self) -> bool:
        """是否允许生成查询模板（数据缺口的关系一律不生成）。"""
        return self.quality == QUALITY_OK


#: 声明顺序即 FACET_RELATIONS / 出边入边表的顺序（会影响每个信息面的取用先后，
#: 不要随意重排：food 面必须 do_eat → recommand_eat → no_eat）。
RELATION_CATALOG: dict[str, RelationSpec] = {
    spec.key: spec
    for spec in (
        RelationSpec(
            key="has_symptom", label="常见症状", evidence_label="症状",
            facet="symptoms", from_label="Disease", to_label="Symptom",
        ),
        RelationSpec(
            key="acompany_with", label="可能并发症", evidence_label="并发症",
            facet="complications", from_label="Disease", to_label="Disease",
        ),
        RelationSpec(
            key="command_drug", label="常用药物", evidence_label="药品",
            facet="drugs", from_label="Disease", to_label="Drug",
        ),
        RelationSpec(
            key="recommand_drug", label="推荐药物", evidence_label="药品",
            facet="drugs", from_label="Disease", to_label="Drug",
        ),
        RelationSpec(
            key="do_eat", label="适宜食物", evidence_label="宜吃",
            facet="food", from_label="Disease", to_label="Food",
        ),
        RelationSpec(
            key="recommand_eat", label="推荐食物", evidence_label="宜吃",
            facet="food", from_label="Disease", to_label="Food",
        ),
        RelationSpec(
            key="no_eat", label="应避免食物", evidence_label="忌吃",
            facet="food", from_label="Disease", to_label="Food",
        ),
        RelationSpec(
            key="need_check", label="常用检查", evidence_label="检查",
            facet="checks", from_label="Disease", to_label="Check",
        ),
        RelationSpec(
            key="belongs_to", label="就诊科室", evidence_label="科室",
            facet="department", from_label="Disease", to_label="Department",
        ),
        RelationSpec(
            key="drugs_of", label="生产厂商", evidence_label="厂商",
            facet="manufacturer", from_label="Drug", to_label="Producer",
            quality=QUALITY_DATA_GAP,
        ),
    )
}

#: 允许出现在查询白名单里的关系（含数据缺口的关系：它仍登记，只是不生成模板）。
RELATIONS: frozenset[str] = frozenset(RELATION_CATALOG)

#: 关系 → 正向中文谓词（证据句使用）
RELATION_PREDICATES: dict[str, str] = {
    key: spec.label for key, spec in RELATION_CATALOG.items()
}

#: 关系 → 依据面板短标签
RELATION_LABELS: dict[str, str] = {
    key: spec.evidence_label for key, spec in RELATION_CATALOG.items()
}

#: 信息面 → 关系（按声明顺序；数据缺口的关系仍登记，避免"面存在但关系缺失"）
FACET_RELATIONS: dict[str, tuple[str, ...]] = {}
for _spec in RELATION_CATALOG.values():
    FACET_RELATIONS[_spec.facet] = (
        *FACET_RELATIONS.get(_spec.facet, ()),
        _spec.key,
    )
del _spec

#: 关系 → 信息面
FACET_OF_RELATION: dict[str, str] = {
    key: spec.facet for key, spec in RELATION_CATALOG.items()
}


def _edges(group: str, *, only_usable: bool) -> dict[str, tuple[str, ...]]:
    table: dict[str, tuple[str, ...]] = {}
    for spec in RELATION_CATALOG.values():
        if only_usable and not spec.is_usable:
            continue
        label = getattr(spec, group)
        table[label] = (*table.get(label, ()), spec.key)
    return table


#: 出边：主体标签 → 允许的关系（数据缺口的关系不出现，邻域兜底因此拿不到它）
OUT_EDGES: dict[str, tuple[str, ...]] = _edges("from_label", only_usable=True)

#: 入边：目标标签 → 允许的反向关系
IN_EDGES: dict[str, tuple[str, ...]] = _edges("to_label", only_usable=True)

#: 图谱标签 → 领域实体类型值（``EntityType`` 的 value）
ENTITY_TYPE_BY_LABEL: dict[str, str] = {
    "Disease": "disease",
    "Symptom": "symptom",
    "Drug": "drug",
    "Food": "food",
    "Check": "exam",
    "Department": "department",
    "Producer": "manufacturer",
}

#: 图谱标签 → 用户可读的节点类别名（用于计数证据句）
NODE_LABELS: dict[str, str] = {
    "Disease": "疾病",
    "Symptom": "症状",
    "Drug": "药品",
    "Food": "食物",
    "Check": "检查",
    "Department": "科室",
    "Producer": "厂商",
}

#: 可作为查询主体的标签（Producer 数据不可用，永不作主体；顺序即匹配优先级）
SUBJECT_LABEL_ORDER: tuple[str, ...] = (
    "Disease", "Symptom", "Drug", "Food", "Check", "Department",
)

#: 实体类型值 → 图谱标签（子图适配器使用）
SUBJECT_LABELS: dict[str, str] = {
    ENTITY_TYPE_BY_LABEL[label]: label
    for label in SUBJECT_LABEL_ORDER
    if label in ENTITY_TYPE_BY_LABEL
}

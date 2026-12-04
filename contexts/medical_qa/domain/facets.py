"""领域常量：信息面（facet）→ 图谱关系 / 属性（v5 批次 2）。

作用：把"问题类型"从"18 类白名单查询"里解耦出来。检索层不再问"这是第几类问题"，
而是问"这次需要哪些信息面"，再由子图适配器按 facet 拉取**实体周围的事实**。

这样做的原因（v5 设计约束）：
- 既有 ``CYPHER_TEMPLATES`` 必须**恰好覆盖 18 类**（模块级 raise 守护），
  不能往上加第 19 条模板；facet 是**增强层**，与 18 类契约层并存；
- facet 取值域必须封闭：``FACETS`` 是唯一真源，基础设施层的模板表必须逐个覆盖，
  任一 facet 拼错或漏模板 → 启动即 raise，而不是静默返回空结果。

分层：纯常量与纯函数，不 import 任何 infrastructure。
"""

from __future__ import annotations

from .enums import EntityType, QueryType
from .value_objects import Intent

__all__ = [
    "RELATIONS",
    "DISEASE_PROPERTIES",
    "FACET_RELATIONS",
    "FACET_PROPERTIES",
    "FACETS",
    "QUERY_TYPE_FACETS",
    "facets_for_intent",
    "is_cross_type",
    "root_entity_type",
]

#: 子图适配器允许出现的关系类型（白名单；绝不来自用户输入）
RELATIONS: frozenset[str] = frozenset({
    "has_symptom",
    "acompany_with",
    "no_eat",
    "do_eat",
    "recommand_eat",
    "command_drug",
    "recommand_drug",
    "need_check",
    "belongs_to",
    "drugs_of",
})

#: 允许读取的 Disease 属性（白名单）
DISEASE_PROPERTIES: frozenset[str] = frozenset({
    "desc", "cause", "prevent", "cure_lasttime", "cure_way", "cure_prob", "easy_get",
})

#: facet → 需要拉取的关系（方向由适配器按"主体标签 + 关系"决定）
FACET_RELATIONS: dict[str, tuple[str, ...]] = {
    "definition": (),                                   # 只用属性 desc
    "cause": (),                                        # cause
    "prevention": (),                                   # prevent
    "treatment": (),                                    # cure_way / cure_lasttime / cure_prob
    "susceptible": (),                                  # easy_get
    "symptoms": ("has_symptom",),
    "drugs": ("command_drug", "recommand_drug"),
    "food": ("do_eat", "recommand_eat", "no_eat"),
    "checks": ("need_check",),
    "complications": ("acompany_with",),
    "department": ("belongs_to",),
    "manufacturer": ("drugs_of",),
}

#: facet → 需要读取的属性
FACET_PROPERTIES: dict[str, tuple[str, ...]] = {
    "definition": ("desc",),
    "cause": ("cause",),
    "prevention": ("prevent",),
    "treatment": ("cure_way", "cure_lasttime", "cure_prob"),
    "susceptible": ("easy_get",),
    "symptoms": (),
    "drugs": (),
    "food": (),
    "checks": (),
    "complications": (),
    "department": (),
    "manufacturer": (),
}

FACETS: frozenset[str] = frozenset(FACET_RELATIONS)

#: 18 类固定问答 → 需要的信息面（"症状—疾病"额外带 drugs/food/checks 供 2 跳）
QUERY_TYPE_FACETS: dict[QueryType, tuple[str, ...]] = {
    QueryType.DISEASE_SYMPTOMS: ("symptoms",),
    QueryType.SYMPTOM_DISEASES: ("symptoms", "drugs", "food", "checks"),
    QueryType.DISEASE_CAUSE: ("cause",),
    QueryType.DISEASE_PREVENTION: ("prevention",),
    QueryType.DISEASE_TREATMENT_PERIOD: ("treatment",),
    QueryType.DISEASE_TREATMENT: ("treatment",),
    QueryType.DISEASE_CURE: ("treatment",),
    QueryType.DISEASE_SUSCEPTIBLE: ("susceptible",),
    QueryType.DISEASE_DESC: ("definition", "symptoms"),
    QueryType.DISEASE_COMPLICATION: ("complications",),
    QueryType.DISEASE_AVOID_FOOD: ("food",),
    QueryType.DISEASE_RECOMMENDED_FOOD: ("food",),
    QueryType.FOOD_DISEASES_RESTRICTED: ("food",),
    QueryType.FOOD_DISEASES_RECOMMENDED: ("food",),
    QueryType.DISEASE_DRUGS: ("drugs",),
    QueryType.DRUG_DISEASES: ("drugs",),
    QueryType.DISEASE_EXAMS: ("checks",),
    QueryType.EXAM_DISEASES: ("checks",),
}

#: 开放式问题：取全部关系面，但由适配器做每关系封顶
#:
#: ``department`` 必须在内：``belongs_to`` 没有任何对应 QueryType，
#: 若开放面也拿不到它，"感冒应该挂什么科室"这类问题永远无解（审计 A17/A18）。
#: 非 Disease 根实体没有该关系，适配器会自然跳过，代价仅一次 Cypher。
#: ``manufacturer`` 刻意**不在内**：库内 Producer 名等于药品名（数据缺陷），
#: 暴露只会产出"X 的生产厂商是 X"，待数据修复后再议。
_OPEN_FACETS: tuple[str, ...] = (
    "definition", "cause", "symptoms", "drugs", "food",
    "checks", "complications", "treatment", "department",
)


def facets_for_intent(intent: Intent) -> tuple[str, ...]:
    """返回本次检索要拉取的信息面；跨类型时补上"症状→疾病"与目标面。"""
    qt = intent.query_type
    facets = QUERY_TYPE_FACETS.get(qt)
    if facets is None:
        facets = _OPEN_FACETS
    if is_cross_type(intent):
        # 例：症状主体 + 用药问题 → 先按症状找疾病，再取疾病用药
        facets = tuple(dict.fromkeys((*facets, "symptoms")))
    return facets


def is_cross_type(intent: Intent) -> bool:
    """主体类型与问题类型期望的主体类型不一致（如 "发烧吃什么药"）。"""
    expected = intent.query_type.subject_type
    actual = intent.subject.type
    if expected is EntityType.UNKNOWN or actual is EntityType.UNKNOWN:
        return False
    return actual is not expected


def root_entity_type(intent: Intent) -> EntityType:
    return intent.subject.type

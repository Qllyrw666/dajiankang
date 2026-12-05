"""问答「面向」（aspect）：用户到底在问哪个方面。

为什么单独一层：科室、厂商这类问题没有对应的固定问答类型——18 类是需求第 9 章
契约，不能加第 19 类；但检索必须知道该取哪个信息面，否则只能拿到"与主体相关"
的证据（问科室却取到治疗方式，模型再拿常识补一个科室名，就是「低钙血症 →
内分泌科」那条缺陷）。

约定（v6）：
- aspect **不进入** ``Intent``：``Intent`` 是 frozen dataclass 且有 6 处重建点
  （``graph.py`` 的 rejected / open 改判 / inherit、``value_objects.with_subject``、
  ``llm_intent`` 兜底、``services.recognize``），新字段会静默丢；
- aspect 作为内部标记 ``aspect:<facet>`` 随 ``internal_flags`` 流转，
  **本模块是唯一读写该标记的地方**（其它模块只调 ``aspect_of_flags``）；
- 本模块只依赖 domain（关系目录 / 依据标签），零 IO、零 LLM。

阈值的取舍：识别用窄正则而不是关键词大海捞针——科室问题的共同点是「触发词 + 科」，
而"内科治疗""妇科检查"这类正文不会带触发词，因此不会误命中。
"""

from __future__ import annotations

import re
from typing import Sequence

from contexts.medical_qa.domain.enums import EntityType
from contexts.medical_qa.domain.relations import RELATION_CATALOG, RELATION_LABELS

__all__ = [
    "ASPECT_PREFIX",
    "ASPECT_DEPARTMENT",
    "ASPECT_FACETS",
    "STRONG_ASPECTS",
    "detect_aspect",
    "detect_aspects",
    "strip_aspect_phrases",
    "aspect_flag",
    "aspect_of_flags",
    "aspect_label",
    "aspect_target_label",
    "aspect_allows_documents",
    "grouped_facts",
    "missing_aspect_text",
    "missing_aspects_text",
    "evidence_covers_aspect",
]

ASPECT_PREFIX = "aspect:"
ASPECT_DEPARTMENT = "department"

#: 触发词 + 4 字以内 + 「科」：覆盖「看什么科 / 挂哪个科 / 属于哪科 / 去哪个科室」。
#: 不含单纯的「科」字，避免「内科治疗」「妇科检查」这类正文误命中。
_DEPARTMENT_PATTERN = re.compile(r"(?:看|挂|去|就诊|属于|归|哪个|哪家)[^，。？！,?!]{0,4}(?:科室|科)")

#: 其余面向的规则。它们大多**已有**对应的 18 类关键词（吃什么药 → disease_drugs），
#: 因此只在 18 类没有把握（走了低置信度默认）时才接管，见 ``STRONG_ASPECTS``。
_DRUG_PATTERN = re.compile(
    r"(?:吃|服|用|买|开)什么药|什么药|常用药|推荐药|特效药|"
    r"治什么病|治疗什么病|主治什么|适应证|适应症"
)
_CHECK_PATTERN = re.compile(r"(?:做|查|需要)什么检查|检查什么|查什么|哪些检查|需要查")
_FOOD_PATTERN = re.compile(r"不能吃|忌口|忌吃|避免吃|吃什么好|适合吃|宜吃|饮食注意")
_COMPLICATION_PATTERN = re.compile(r"并发症|合并症|会引起什么|导致什么病")
_MANUFACTURER_PATTERN = re.compile(r"厂家|厂商|生产商|生产厂家|哪个厂|哪家厂")

_ASPECT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (ASPECT_DEPARTMENT, _DEPARTMENT_PATTERN),
    ("drugs", _DRUG_PATTERN),
    ("checks", _CHECK_PATTERN),
    ("food", _FOOD_PATTERN),
    ("complications", _COMPLICATION_PATTERN),
    ("manufacturer", _MANUFACTURER_PATTERN),
)

#: 依据闸门专用的**放宽版**用药问法：「并发症和用药」这种并列问法里没有「什么药」的
#: 搭配，窄正则必然漏掉；放宽只作用于闸门（``detect_aspects``），**不进路由**，
#: 所以不会把「感冒用药注意什么」的问题类型翻掉（黄金集零回归）。
_GROUNDING_DRUG_PATTERN = re.compile(
    r"(?:吃|服|用|买|开)什么药|什么药|常用药|推荐药|特效药|"
    r"用药|服药|药物|药品|"
    r"治什么病|治疗什么病|主治什么|适应证|适应症"
)

_GROUNDING_ASPECT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (aspect, _GROUNDING_DRUG_PATTERN if aspect == "drugs" else pattern)
    for aspect, pattern in _ASPECT_PATTERNS
)

#: 与 facet 同名的面向集合（``domain.facets`` 的 FACETS 去掉非面向项）。
#: 只用于把"问题类型"翻译成"必须有依据的属性"，不做任何检索决策。
ASPECT_FACETS: frozenset[str] = frozenset({
    ASPECT_DEPARTMENT,
    "drugs",
    "checks",
    "food",
    "complications",
    "symptoms",
})

#: 「强面向」：18 类里**没有**对应类型，识别到就无条件接管问题类型。
#: 其余面向只在规则只能给出低置信度默认值时接管——否则「感冒吃什么药」这类
#: 已经由 18 类关键词正确分类的问题会被改写类型，36 条黄金集直接翻转。
STRONG_ASPECTS: frozenset[str] = frozenset({ASPECT_DEPARTMENT, "manufacturer"})

#: 面向 → 用户可读的方面名称（不得出现关系 / facet / 端口等内部词）
_ASPECT_LABELS: dict[str, str] = {
    "department": "就诊科室",
    "drugs": "用药",
    "checks": "检查",
    "food": "饮食",
    "complications": "并发症",
    "symptoms": "症状",
    "manufacturer": "生产厂商",
}

#: 同一面向里的分组标题（键是证据 ``metadata['relation']``）。
#: 科室两条通道口径不同，分组展示比并集更可解释：属性是分诊口径（含上级科室），
#: 关系是图谱的单一科室节点。实测两套名称完全一致（54/54），分组只为标注口径。
_GROUP_TITLES: dict[str, dict[str, str]] = {
    "department": {
        "cure_department": "建议挂号（分诊口径）",
        "belongs_to": "图谱科室",
    },
}


def detect_aspect(text: str, *, subject_type: EntityType | None = None) -> str:
    """从问题文本（可选：主语类型）识别问答面向；未识别返回空串。

    主语是**科室**时直接判为科室面向：反向问法（「心内科看哪些病」）里"科"出现在
    实体名内部，靠文本触发词永远匹配不到，而科室节点只可能被反问"它收治哪些病"。
    """
    if subject_type is EntityType.DEPARTMENT:
        return ASPECT_DEPARTMENT
    normalized = text or ""
    if not normalized:
        return ""
    for aspect, pattern in _ASPECT_PATTERNS:
        if pattern.search(normalized):
            return aspect
    return ""


def detect_aspects(text: str, *, subject_type: EntityType | None = None) -> tuple[str, ...]:
    """返回问题里**全部**被问到的面向（按在句中出现的位置排序），未识别返回空元组。

    与 ``detect_aspect`` 的分工（**别混用**）：

    - ``detect_aspect`` 只取第一个命中，服务于「面向夺权」（改问题类型/路由），
      口径必须窄——放宽它会让黄金集 36 条的 query_type 集体翻转；
    - 本函数服务于「依据逐项判定」：一问多属性（「并发症和用药」）时不能只认一个，
      且要认「用药」这类没有「什么药」搭配的写法。

    因此本函数**只**用于闸门，不参与任何路由 / 意图构造。
    """
    if subject_type is EntityType.DEPARTMENT:
        return (ASPECT_DEPARTMENT,)
    normalized = text or ""
    if not normalized:
        return ()
    hits: list[tuple[int, str]] = []
    seen: set[str] = set()
    for aspect, pattern in _GROUNDING_ASPECT_PATTERNS:
        match = pattern.search(normalized)
        if match is None or aspect in seen:
            continue
        seen.add(aspect)
        hits.append((match.start(), aspect))
    return tuple(aspect for _, aspect in sorted(hits))


def strip_aspect_phrases(text: str) -> str:
    """把问句里的面向触发词抹掉，便于从问句反推「主体」的显示名。

    例：「Brenneman 综合征的并发症和用药」→「Brenneman 综合征的 和 」
    （后续由 ``extract_subject_candidate`` 去填充词）。
    """
    cleaned = text or ""
    for _, pattern in _GROUNDING_ASPECT_PATTERNS:
        cleaned = pattern.sub(" ", cleaned)
    return cleaned


def aspect_flag(aspect: str) -> str:
    return f"{ASPECT_PREFIX}{aspect}" if aspect else ""


def aspect_of_flags(flags: object) -> str:
    """从 ``internal_flags`` 里取出面向；未知/缺失返回空串（不抛）。"""
    for flag in flags or ():
        text = str(flag)
        if text.startswith(ASPECT_PREFIX):
            value = text[len(ASPECT_PREFIX):].strip()
            if value:
                return value
    return ""


def aspect_label(aspect: str) -> str:
    return _ASPECT_LABELS.get(aspect, "相关信息")


#: 开集面向：症状 / 并发症不是闭集，文献确实能补充，允许文献参与检索。
#: 其余面向（科室 / 药品 / 检查 / 饮食 / 厂商）是闭集，文献对它们的覆盖极低
#: （25 篇 PDF 对 8,800 个病），跑文献只会多一次幻觉机会和 2~3 秒延迟。
_MULTI_SOURCE_ASPECTS: frozenset[str] = frozenset({"symptoms", "complications"})


def aspect_allows_documents(aspect: str) -> bool:
    return aspect in _MULTI_SOURCE_ASPECTS


def aspect_target_label(aspect: str) -> str:
    """该面向的**目标节点标签**（名称守卫的白名单来源）；未知返回空串。"""
    for spec in RELATION_CATALOG.values():
        if spec.facet == aspect and spec.is_usable:
            return spec.to_label
    return ""


def _fact_value(item: object) -> str:
    """取证据里的宾语值：优先 ``metadata['value']``，退化到拆 content 的最后一段。"""
    metadata = getattr(item, "metadata", None) or {}
    value = str(metadata.get("value") or "").strip()
    if value:
        return value
    content = str(getattr(item, "content", "") or "")
    parts = content.split(" ")
    return parts[-1].strip() if parts else ""


def evidence_covers_aspect(evidence: object, aspect: str) -> bool:
    """证据里是否存在**该面向**的条目（闸门的唯一判据）。

    文献证据没有 facet 标注，按「不覆盖」处理：文献不能证明"某病挂某科"这类
    结构化事实，用它会退回到"看起来答了"。
    """
    if not aspect:
        return True
    for item in getattr(evidence, "items", ()) or ():
        metadata = getattr(item, "metadata", None) or {}
        if str(metadata.get("facet") or "") == aspect:
            return True
    return False


def grouped_facts(evidence: object, aspect: str) -> list[str]:
    """把该面向的证据按口径分组，产出可读的事实行（组内去重、组间顺序固定）。"""
    if not aspect:
        return []
    groups: dict[str, list[str]] = {}
    titles = _GROUP_TITLES.get(aspect, {})
    for item in getattr(evidence, "items", ()) or ():
        metadata = getattr(item, "metadata", None) or {}
        if str(metadata.get("facet") or "") != aspect:
            continue
        relation = str(metadata.get("relation") or "")
        title = titles.get(relation) or RELATION_LABELS.get(relation) or aspect_label(aspect)
        value = _fact_value(item)
        if not value:
            continue
        bucket = groups.setdefault(title, [])
        if value not in bucket:
            bucket.append(value)
    # 组间顺序：先「分诊口径」后「图谱口径」；其余按出现顺序
    ordered = [title for title in (titles.get(key) for key in titles) if title in groups]
    ordered += [title for title in groups if title not in ordered]
    return [f"{title}：{'、'.join(groups[title])}" for title in ordered]


def missing_aspect_text(subject: str, aspect: str, *, note: str = "") -> str:
    """依据未覆盖该面向时的确定性话术（不含任何内部术语）。"""
    name = (subject or "该对象").strip() or "该对象"
    body = f"现有资料未收录「{name}」的{aspect_label(aspect)}信息。"
    if note:
        body += note
    return body


def missing_aspects_text(
    subject: str, aspects: Sequence[str], *, note: str = ""
) -> str:
    """多属性一次性拒答的一句话话术（顺序即调用方传入顺序）。"""
    name = (subject or "该对象").strip() or "该对象"
    labels = "、".join(aspect_label(a) for a in aspects if a)
    if not labels:
        labels = "相关信息"
    body = f"现有资料未收录「{name}」的{labels}信息。"
    if note:
        body += note
    return body


#: 关系目录里登记但数据不可用的方面（如厂商），话术需要说明是数据缺口而非没查到。
DATA_GAP_FACETS: frozenset[str] = frozenset(
    spec.facet for spec in RELATION_CATALOG.values() if not spec.is_usable
)

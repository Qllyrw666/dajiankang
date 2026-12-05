"""无依据硬闸门：主体落地 + 属性逐项落地（确定性、零 LLM、零 IO）。

为什么还要再加一道闸门（2026-12-05 评审 §4.2）：
既有的三道闸门都只判「证据整体是否沾边」——

- ``chain_partial``：组合链第二跳一条都没拿到；
- ``aspect_missing``：证据里没有用户所问的那个 facet（只在面向夺权成功时才有）；
- ``no_relevant_evidence``：文献条目全不命中问题锚点。

它们**都不检查**「问题主体是否真的出现在证据里」，也不检查「用户问的每个属性是否
都有直接陈述它的依据」。于是「Brenneman 综合征的并发症和用药」可以带着两条
「儿童肥胖 / 2 型糖尿病」文献一路走到 LLM：模型先用参数化知识补一段定义，
再把无关召回当内容转述——用户看到"未收录"后面还跟着三段科普。

本模块只回答两个问题（逐项判定、互不连带）：

1. **I1 主体落地**：问题主体（含别名）必须出现在证据文本或 ``metadata.entity``；
2. **I2/I3 属性落地**：每个被问到的属性都必须有直接陈述它的证据；某属性不满足
   只拒该项（``missing_aspects``），不连带其它属性。

判定刻意保守（宁可放行，不可误杀）：
- 证据带显式 ``facet`` / ``query_type`` / ``locator`` 且都不匹配 → 判「该属性没依据」；
- 证据完全不带这些标注（旧适配器 / 测试替身）→ 返回 ``None``（未知），不判否，
  交给既有相关依据闸门；
- 图谱证据以主体为参数查询，天然指向主体（沿用 ``evidence_targets_subject`` 的口径）；
- 开集面向（症状 / 并发症）允许文献补充，闭集面向（科室 / 用药 / 检查 / 饮食 /
  厂商）只认带 facet 的结构化证据——文献不能证明"某病挂某科"。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from contexts.medical_qa.application.aspect import (
    ASPECT_FACETS,
    detect_aspects,
    missing_aspects_text,
    strip_aspect_phrases,
)
from contexts.medical_qa.domain.enums import SourceType
from contexts.medical_qa.domain.evidence_relevance import subject_is_placeholder
from contexts.medical_qa.domain.evidence_rules import evidence_targets_subject
from contexts.medical_qa.domain.facets import QUERY_TYPE_FACETS
from contexts.medical_qa.domain.rules import extract_subject_candidate
from contexts.medical_qa.domain.value_objects import EvidenceBundle, Intent

__all__ = [
    "NO_GROUNDING_FLAG",
    "ASPECT_PARTIAL_FLAG",
    "NO_GROUNDING_TEXT",
    "GroundingResult",
    "expected_aspects",
    "judge_grounding",
    "refusal_text",
]

#: 主体/属性都没有直接依据：**不写 degrade_reasons**（否则 degraded=true，
#: 把"未收录"污染成"服务降级"，见 I5）
NO_GROUNDING_FLAG = "no_grounding_evidence"

#: 只有部分属性有依据（已作答的部分保留，其余属性逐项拒答）
ASPECT_PARTIAL_FLAG = "aspect_partial"

#: 主体未识别且问题里提不出属性时的兜底话术
NO_GROUNDING_TEXT = "现有资料未收录「{subject}」的相关信息。"

#: 开集面向：文献能直接陈述它（症状 / 并发症），允许文献作为依据
_OPEN_ASPECTS: frozenset[str] = frozenset({"symptoms", "complications"})

#: 拒答话术里主体显示名的最大长度（I4：整句 ≤60 字）
_MAX_SUBJECT_CHARS = 20


@dataclass(frozen=True)
class GroundingResult:
    """闸门判定结果（``missing_aspects`` 为空才算全部属性都有依据）。"""

    expected: tuple[str, ...] = ()
    missing_aspects: tuple[str, ...] = ()
    subject_missing: bool = False

    @property
    def refused(self) -> bool:
        """是否**整题**无依据：主体没落地，或所问属性一个都没落地。"""
        if self.subject_missing:
            return True
        return bool(self.expected) and len(self.missing_aspects) == len(self.expected)

    @property
    def partial(self) -> bool:
        """是否有部分属性缺依据（其余属性照常作答，缺的逐项拒）。"""
        return bool(self.missing_aspects) and not self.refused


def _query_aspect(intent: Intent) -> str:
    """问题类型自带的属性（如 ``DISEASE_DRUGS`` → drugs）。

    只取**第一个** facet：``SYMPTOM_DISEASES`` 的 facets 里还带着 drugs/food/checks
    （给二跳检索用），它们不是"用户问的属性"，一并算进来会让正常问题被误拒。
    """
    facets = QUERY_TYPE_FACETS.get(intent.query_type) or ()
    first = facets[0] if facets else ""
    return first if first in ASPECT_FACETS else ""


def expected_aspects(question: str, intent: Intent) -> tuple[str, ...]:
    """本次回答**必须逐项有依据**的属性集合（问句识别 ∪ 问题类型自带）。"""
    asked = list(detect_aspects(question, subject_type=intent.subject.type))
    typed = _query_aspect(intent)
    if typed and typed not in asked:
        asked.append(typed)
    return tuple(asked)


def _explicit_verdict(item: object, aspect: str, intent: Intent, typed: str) -> bool | None:
    """单条证据是否「直接陈述了该属性」；无标注返回 ``None``（未知）。"""
    metadata = getattr(item, "metadata", None) or {}
    facet = str(metadata.get("facet") or "")
    if facet:
        return facet == aspect
    query_type = str(metadata.get("query_type") or "")
    if query_type:
        # 18 类模板以主体为参数查询，命中的模板就是"该属性"的直接陈述
        return query_type == intent.query_type.value and typed == aspect
    locator = str(getattr(item, "locator", "") or "")
    if typed and locator == intent.query_type.value:
        # 离线替身 / 旧适配器把问题类型写在 locator 上
        return typed == aspect
    return None


def _aspect_verdict(bundle: EvidenceBundle, aspect: str, intent: Intent, typed: str) -> bool | None:
    saw_explicit_miss = False
    for item in bundle.items:
        verdict = _explicit_verdict(item, aspect, intent, typed)
        if verdict is True:
            return True
        if verdict is False:
            saw_explicit_miss = True
    if aspect in _OPEN_ASPECTS and any(
        item.source_type is SourceType.MEDICAL_DOCUMENT for item in bundle.items
    ):
        # 症状 / 并发症是开集：文献确实能直接陈述它（文献本身还要过相关依据闸门）
        return True
    return False if saw_explicit_miss else None


def judge_grounding(
    *,
    question: str,
    intent: Intent,
    bundle: EvidenceBundle,
) -> GroundingResult:
    """判定主体与每个属性是否落地（纯函数；无证据时不判否，交给空结果分支）。"""
    expected = expected_aspects(question, intent)
    if bundle.is_empty:
        return GroundingResult(expected=expected)

    subject = intent.subject
    subject_missing = bool((subject.name or "").strip()) and not evidence_targets_subject(
        bundle, subject
    )
    typed = _query_aspect(intent)
    missing = tuple(
        aspect
        for aspect in expected
        if _aspect_verdict(bundle, aspect, intent, typed) is False
    )
    return GroundingResult(expected=expected, missing_aspects=missing, subject_missing=subject_missing)


#: 并列连词：多属性问句里「A 和 B」只要主体那一段（B 是属性，不是主体）
_DISPLAY_TRIM = re.compile(r"^(.*?)(?:[和与及、]|以及)")
#: 问句里的空词：留着会让显示名变成「X资料」「X情况」
_DISPLAY_NOISE = re.compile(r"有哪些资料|相关资料|资料|信息|方面|情况|建议|注意事项")


def _trim_question_subject(question: str) -> str:
    """从问句反推主体片段：抹掉属性词 → 只取第一个并列项 → 抹掉空词。"""
    body = strip_aspect_phrases(question)
    body = _DISPLAY_NOISE.sub(" ", body)
    match = _DISPLAY_TRIM.match(body)
    if match is not None and match.group(1).strip():
        body = match.group(1)
    return body


def _display_subject(intent: Intent, question: str) -> str:
    """拒答话术里的主体显示名：占位符主体改用「问句去掉属性词」的干净片段。"""
    subject = intent.subject
    name = (subject.name or "").strip()
    if not name:
        return "该对象"
    if subject_is_placeholder(subject, question):
        cleaned = extract_subject_candidate(_trim_question_subject(question))
        if cleaned:
            name = cleaned
    return name[:_MAX_SUBJECT_CHARS]


def refusal_text(question: str, intent: Intent, result: GroundingResult) -> str:
    """确定性拒答话术：一句话、≤60 字、无第二段（I4 / I6）。"""
    name = _display_subject(intent, question)
    if result.expected:
        text = missing_aspects_text(name, result.expected)
    else:
        text = NO_GROUNDING_TEXT.format(subject=name)
    return text


def partial_text(intent: Intent, missing: tuple[str, ...]) -> str:
    """部分属性缺依据时的追加句（独立成段，不并入已作答部分）。"""
    name = (intent.subject.name or intent.subject.display).strip() or "该对象"
    return missing_aspects_text(name[:_MAX_SUBJECT_CHARS], missing)

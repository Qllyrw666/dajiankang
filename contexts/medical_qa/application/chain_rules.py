"""S8a：组合链检测（纯应用层规则，零 IO、零框架依赖）。

背景（v4 评审结论）：单关键词一定会和 18 类固定问答抢权——`常用药` 命中
``DISEASE_DRUGS``(0.70)、`并发症` 命中 ``DISEASE_COMPLICATION``/``DISEASE_SYMPTOMS``
(0.80)，而 drugs/complications **不是** ``STRONG_ASPECTS``，高置信度下 aspect 会被
清空（graph.py 的 ``not default_intent`` 分支），最终落在 18 类模板上，链永远不触发。
因此本模块用**共现**判定：只有「问了一个面 + 又问这个面的下一跳」才认链。

与 aspect 的关系：链的优先级高于 aspect（同属"夺权"机制，只是更强）。
调用点必须在 ``detect_aspect`` **之前**，见 ``graph.understand``。
"""

from __future__ import annotations

import re

from contexts.medical_qa.domain.enums import EntityType

__all__ = [
    "CHAIN_DRUG_TO_OTHER_DISEASES",
    "CHAIN_COMPLICATION_SYMPTOMS",
    "CHAIN_SYMPTOM_DISEASE_DEPARTMENT",
    "CHAIN_KEYS",
    "CHAIN_LABELS",
    "CHAIN_FLAG_PREFIX",
    "detect_chain",
    "chain_flag",
    "chain_of_flags",
]

CHAIN_DRUG_TO_OTHER_DISEASES = "drug_to_other_diseases"
CHAIN_COMPLICATION_SYMPTOMS = "complication_symptoms"
CHAIN_SYMPTOM_DISEASE_DEPARTMENT = "symptom_disease_department"

CHAIN_KEYS: frozenset[str] = frozenset({
    CHAIN_DRUG_TO_OTHER_DISEASES,
    CHAIN_COMPLICATION_SYMPTOMS,
    CHAIN_SYMPTOM_DISEASE_DEPARTMENT,
})

#: 用户可读的链名（出现在"未收录"话术与 trace 里，不得出现内部词）
CHAIN_LABELS: dict[str, str] = {
    CHAIN_DRUG_TO_OTHER_DISEASES: "常用药的其他适应症信息",
    CHAIN_COMPLICATION_SYMPTOMS: "并发症的症状信息",
    CHAIN_SYMPTOM_DISEASE_DEPARTMENT: "症状对应疾病与就诊科室信息",
}

CHAIN_FLAG_PREFIX = "chain:"

#: 第一个面：18 类里已有对应类型的问法
_DRUG_TERMS = re.compile(r"常用药|吃什么药|用什么药|推荐药|哪些药|什么药|药物|药品")
_COMPLICATION_TERMS = re.compile(r"并发症|合并症")

#: 第二跳：必须出现"结果驱动"的问法，否则只是普通单跳
_OTHER_DISEASE_TERMS = re.compile(
    r"还能治|还能用于|还能做什么|还能干嘛|其他疾病|别的病|治哪些病|还有什么病|哪些病"
)
_SYMPTOM_TERMS = re.compile(r"症状|表现|征兆")

#: 科室问法（链 3 的第二跳；本仓没有 department 对应的 QueryType，只能走子图）
_DEPARTMENT_TERMS = re.compile(
    r"看什么科|挂什么科|看哪个科|挂哪个科|什么科室|就诊科室|挂哪科|看哪科|去哪个科|哪个科室"
)

#: 多问句降级：链只答一个链路，句子里还有第二问就退回开放问答，
#: 否则会"答了链路、丢了第二问"，比不答更糟。
_SECOND_QUESTION = re.compile(
    r"[？?][^？?]*[？?]"                      # 两个问号
    r"|那(?:么)?[^？?]{0,10}(?:怎么|如何|怎么办)"
    r"|(?:怎么办|怎么治|如何治|要不要|能不能吃)"
)


def detect_chain(text: str, subject_type: EntityType | None) -> str:
    """识别组合链；未命中返回空串（**不做任何猜测**）。

    判定顺序与优先级（总序）：``shortcut > chain > agent > aspect > fixed > open``，
    本函数只负责 chain 这一层；调用方负责 shortcut 与其余分支。

    依赖主体类型：链 1/2 只对 Disease 成立，链 3 只对 Symptom 成立——
    「感冒看什么科」是单跳科室问题（STRONG aspect），不能误判成链 3。
    """
    body = (text or "").strip()
    if not body or subject_type is None:
        return ""
    if subject_type is EntityType.UNKNOWN:
        return ""
    if _SECOND_QUESTION.search(body):
        return ""

    if subject_type is EntityType.DISEASE:
        if _DRUG_TERMS.search(body) and _OTHER_DISEASE_TERMS.search(body):
            return CHAIN_DRUG_TO_OTHER_DISEASES
        if _COMPLICATION_TERMS.search(body) and _SYMPTOM_TERMS.search(body):
            return CHAIN_COMPLICATION_SYMPTOMS
        return ""

    if subject_type is EntityType.SYMPTOM and _DEPARTMENT_TERMS.search(body):
        return CHAIN_SYMPTOM_DISEASE_DEPARTMENT
    return ""


def chain_flag(chain_key: str) -> str:
    """把链名写成 ``internal_flags`` 中的标记；空串返回空串。"""
    key = (chain_key or "").strip()
    return f"{CHAIN_FLAG_PREFIX}{key}" if key else ""


def chain_of_flags(flags: object) -> str:
    """从 ``internal_flags`` 取回链名；未知/缺失返回空串（不抛）。"""
    for flag in flags or ():
        text = str(flag)
        if text.startswith(CHAIN_FLAG_PREFIX):
            value = text[len(CHAIN_FLAG_PREFIX):].strip()
            if value:
                return value
    return ""

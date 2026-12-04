"""S5：``IntentRecognizerPort`` 的 LLM 兜底实现（FR-003 / 12.2 / 12.3）。

定位：规则识别置信度不足时由应用层调用；**兜底性质**——
- LLM 不可用 / 输出不可解析 / 类型不在白名单 → 返回 ``None``，绝不抛异常；
- 只输出领域对象 ``Intent``，不执行任何查询、不生成用户回答；
- 用户问题只作为 prompt 文本传入（不拼接 Cypher、不接触数据库）；
- 反问句/破坏性输入由上层安全规则先拦截，本模块不重复安全职责。
"""

from __future__ import annotations

import json
import re

from config.logging_config import get_logger

from contexts.medical_qa.domain.enums import EntityType, FoodRelation, QueryType
from contexts.medical_qa.domain.ports import LlmPort
from contexts.medical_qa.domain.rules import SIMPLE_GREETINGS
from contexts.medical_qa.domain.value_objects import HealthEntity, Intent, Question

logger = get_logger(__name__)

__all__ = ["LlmIntentRecognizer", "LLM_INTENT_SYSTEM", "ALLOWED_LLM_QUERY_TYPES"]

LLM_INTENT_SYSTEM = """你是大健康问答系统的意图分类器。只输出一行 JSON，不要任何解释或代码块。
JSON 格式：{"query_type":"<类型>","entity":"<对象名>","entity_type":"<对象类型>"}
query_type 只能是以下之一：
disease_symptoms, symptom_diseases, disease_cause, disease_prevention,
disease_treatment_period, disease_treatment, disease_cure, disease_susceptible,
disease_desc, disease_complication, disease_avoid_food, disease_recommended_food,
food_diseases_restricted, food_diseases_recommended, disease_drugs, drug_diseases,
disease_exams, exam_diseases, open_question, direct_answer
entity_type 只能是：disease, symptom, drug, food, exam, unknown
对象名无法确定时 entity 填空字符串、entity_type 填 unknown。"""

ALLOWED_LLM_QUERY_TYPES: frozenset[str] = frozenset({
    *[q.value for q in QueryType if q.is_fixed],
    QueryType.OPEN_QUESTION.value,
    QueryType.DIRECT_ANSWER.value,
})

_ENTITY_TYPES: dict[str, EntityType] = {
    "disease": EntityType.DISEASE,
    "symptom": EntityType.SYMPTOM,
    "drug": EntityType.DRUG,
    "food": EntityType.FOOD,
    "exam": EntityType.EXAM,
    "unknown": EntityType.UNKNOWN,
}

_JSON_OBJECT = re.compile(r"\{[^{}]*\}")

# 「简单问题直答」的接受条件（FR-024）：与 domain 规则同口径——≤6 字且命中寒暄词。
# 不加这条时，LLM 会把「低钙血症看什么科」判成 direct_answer，用户收到一句寒暄。
_DIRECT_ANSWER_MAX_CHARS = 6


def _is_greeting(text: str) -> bool:
    normalized = " ".join((text or "").split())
    if not normalized or len(normalized) > _DIRECT_ANSWER_MAX_CHARS:
        return False
    lowered = normalized.lower()
    return any(greeting in lowered for greeting in SIMPLE_GREETINGS)


class LlmIntentRecognizer:
    """规则识别失败时的 LLM 兜底；构造不发起任何网络请求。"""

    def __init__(self, llm: LlmPort) -> None:
        self._llm = llm

    def recognize(self, question: Question) -> Intent | None:
        """返回 ``Intent`` 或 ``None``；任何故障/不可解析结果都返回 ``None``。"""
        try:
            raw = self._llm.chat(
                LLM_INTENT_SYSTEM,
                f"用户问题：{question.normalized}\n请只输出一行 JSON。",
            )
        except Exception as exc:
            logger.warning("LLM 意图兜底不可用，放弃兜底: %s", type(exc).__name__)
            return None
        return self._parse(raw, question.normalized)

    @staticmethod
    def _parse(raw: str, normalized_question: str) -> Intent | None:
        try:
            match = _JSON_OBJECT.search(str(raw or ""))
            if match is None:
                return None
            data = json.loads(match.group(0))
            if not isinstance(data, dict):
                return None
            qt_value = str(data.get("query_type") or "")
            if qt_value not in ALLOWED_LLM_QUERY_TYPES:
                return None
            query_type = QueryType(qt_value)
            # 「简单问题直答」只对 ≤6 字寒暄开放：LLM 把业务问题判成直答时放弃兜底，
            # 让 ``understand`` 保留规则结果（宁可答得保守，也不回一句寒暄）。
            if query_type is QueryType.DIRECT_ANSWER and not _is_greeting(normalized_question):
                logger.info("LLM 意图兜底把业务问题判成直答，已放弃（保留规则结果）")
                return None
            # entity_type 同样只接受白名单；非法值视为不可信输出，整条放弃兜底
            et_value = str(data.get("entity_type") or "unknown")
            if et_value not in _ENTITY_TYPES:
                return None
            entity_type = _ENTITY_TYPES[et_value]
            entity_name = str(data.get("entity") or "").strip()
            subject = HealthEntity(entity_name[:100], entity_type)
            return Intent(
                query_type=query_type,
                subject=subject,
                food_relation=(
                    FoodRelation.RESTRICTED
                    if qt_value in (
                        QueryType.DISEASE_AVOID_FOOD.value,
                        QueryType.FOOD_DISEASES_RESTRICTED.value,
                    )
                    else FoodRelation.RECOMMENDED
                ),
                confidence=0.7,
                raw_question=normalized_question,
            )
        except Exception as exc:
            logger.warning("LLM 意图输出解析失败，放弃兜底: %s", type(exc).__name__)
            return None

    def ping(self) -> bool:
        try:
            return bool(self._llm.ping())
        except Exception as exc:
            logger.warning("LLM 意图兜底 ping 失败: %s", type(exc).__name__)
            return False

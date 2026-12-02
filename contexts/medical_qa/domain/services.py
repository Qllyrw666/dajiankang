"""领域服务：基于规则的问题理解（FR-002/003）。

纯 Python，不依赖 LLM / 数据库 / 框架。规则可用构造函数注入替换或扩展，
以满足 NFR-MNT-01（新增知识类型）与 NFR-MNT-02（扩展问答场景）。

S4 会注入图谱实体词典作为 entity_hints，S5 在规则识别置信度不足时用 LLM 兜底。
"""

from __future__ import annotations

from .enums import (
    FOOD_RELATION_BY_QUERY_TYPE,
    EntityType,
    FoodRelation,
    QueryType,
)
from .rules import (
    DEFAULT_INTENT_RULES,
    IntentRule,
    assess_query_safety,
    default_query_type_for,
    extract_subject_candidate,
    food_relation_from,
)
from .value_objects import HealthEntity, Intent, QuerySafety, Question

# 当主体是食品、但问题按「疾病—食品」规则命中时，翻转为「食品—疾病」反向查询
_FOOD_REVERSE_MAP: dict[QueryType, QueryType] = {
    QueryType.DISEASE_AVOID_FOOD: QueryType.FOOD_DISEASES_RESTRICTED,
    QueryType.DISEASE_RECOMMENDED_FOOD: QueryType.FOOD_DISEASES_RECOMMENDED,
}


class RuleBasedIntentRecognizer:
    """规则优先的问题理解服务。"""

    def __init__(self, rules: tuple[IntentRule, ...] = DEFAULT_INTENT_RULES) -> None:
        # 优先级降序；同优先级按最长关键词优先，保证「不能吃什么」胜过「吃什么」
        self.rules: tuple[IntentRule, ...] = tuple(
            sorted(
                rules,
                key=lambda r: (-r.priority, -r.max_keyword_length, r.query_type.value),
            )
        )

    def assess(self, question: Question) -> QuerySafety:
        """12.7 / 13.1：查询安全判定。"""
        return assess_query_safety(question)

    def recognize(
        self,
        question: Question,
        entity_hints: tuple[HealthEntity, ...] = (),
    ) -> Intent:
        text = question.normalized

        safety = self.assess(question)
        if safety.is_rejected:
            return Intent(
                query_type=QueryType.REJECTED,
                subject=HealthEntity("", EntityType.UNKNOWN),
                confidence=1.0,
                raw_question=text,
            )

        matched: tuple[str, ...] = ()
        query_type: QueryType | None = None
        for rule in self.rules:
            hits = tuple(k for k in rule.keywords if k in text)
            if hits:
                query_type = rule.query_type
                matched = hits
                break

        if query_type is None:
            query_type = default_query_type_for(text, entity_hints)
            confidence = 0.6 if query_type is not QueryType.OPEN_QUESTION else 0.4
        else:
            confidence = 0.9 if entity_hints else 0.75

        # 主体为食品时，把「疾病—忌吃/宜吃食品」翻转为「食品—疾病」反向查询（FR-016）
        if entity_hints and entity_hints[0].type is EntityType.FOOD:
            if query_type in _FOOD_REVERSE_MAP:
                query_type = _FOOD_REVERSE_MAP[query_type]
            elif query_type is QueryType.OPEN_QUESTION:
                query_type = (
                    QueryType.FOOD_DISEASES_RESTRICTED
                    if food_relation_from(text) is FoodRelation.RESTRICTED
                    else QueryType.FOOD_DISEASES_RECOMMENDED
                )

        subject = self._resolve_subject(text, matched, query_type, entity_hints)
        food_relation = FOOD_RELATION_BY_QUERY_TYPE.get(query_type, food_relation_from(text))

        return Intent(
            query_type=query_type,
            subject=subject,
            food_relation=food_relation,
            confidence=confidence,
            raw_question=text,
        )

    @staticmethod
    def _resolve_subject(
        text: str,
        matched: tuple[str, ...],
        query_type: QueryType,
        entity_hints: tuple[HealthEntity, ...],
    ) -> HealthEntity:
        subject_type = query_type.subject_type
        for hint in entity_hints:
            if hint.type is subject_type or subject_type is EntityType.UNKNOWN:
                return hint
        candidate = extract_subject_candidate(text, matched)
        return HealthEntity(candidate, subject_type)


__all__ = ["RuleBasedIntentRecognizer"]

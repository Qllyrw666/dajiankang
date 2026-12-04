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

# 意图—主体类型一致性归一（P0-3）。
#
# 起因：「症状—疾病」的关键词「什么病」过于宽泛（审计 B01/C14），会把
# 「感冒是什么病」「芝麻适合什么病人吃」都判成症状—疾病；此时主体其实是
# 疾病/食品，用症状模板查图谱必然为空，只能靠子图兜底。
#
# 为什么用**已解析主体**而不是 ``entity_hints[0]``：双标签词（「头痛」「便秘」
# 同时是 Disease 与 Symptom）在 ``_resolve_subject`` 里已按问题类型选出正确
# 的那一个实体，用 hint[0] 会把它翻错（「头痛可能是什么病」应保持症状—疾病）。
#
# 为什么只从 ``SYMPTOM_DISEASES`` 出发：它是唯一被超宽关键词命中的类型，控制
# 爆炸半径；同时**不碰**跨类型（如「发烧吃什么药」的 DISEASE_DRUGS），
# 跨类型仍由检索层的症状→疾病二跳处理。
_SUBJECT_TYPE_FIXUPS: dict[tuple[QueryType, EntityType], QueryType] = {
    (QueryType.SYMPTOM_DISEASES, EntityType.DISEASE): QueryType.DISEASE_DESC,
    (QueryType.SYMPTOM_DISEASES, EntityType.FOOD): QueryType.FOOD_DISEASES_RECOMMENDED,
    (QueryType.SYMPTOM_DISEASES, EntityType.DRUG): QueryType.DRUG_DISEASES,
    (QueryType.SYMPTOM_DISEASES, EntityType.EXAM): QueryType.EXAM_DISEASES,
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

        # 主体是症状、却被「是什么」类关键词判成疾病—描述（如「嗓子疼是什么情况？」）：
        # 症状名不可能是 Disease 节点名，按主体类型修正为症状—疾病。
        # 只对「疾病—描述 + 首要实体为症状」这一组合生效，疾病问题（如「高血压是什么情况」）
        # 仍走疾病—描述，不受影响。
        if (
            query_type is QueryType.DISEASE_DESC
            and entity_hints
            and entity_hints[0].type is EntityType.SYMPTOM
        ):
            query_type = QueryType.SYMPTOM_DISEASES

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

        # 意图—主体类型一致性归一（P0-3）：见 ``_SUBJECT_TYPE_FIXUPS`` 的说明。
        # 主体保持已解析的那个实体不变，只把"问题类型"换成主体自己的类型。
        if entity_hints:
            fixup = _SUBJECT_TYPE_FIXUPS.get((query_type, subject.type))
            if fixup is not None:
                # 食品方向必须按问题里的"能吃/不能吃"语义重算，不能固定成推荐。
                if (
                    fixup is QueryType.FOOD_DISEASES_RECOMMENDED
                    and food_relation_from(text) is FoodRelation.RESTRICTED
                ):
                    fixup = QueryType.FOOD_DISEASES_RESTRICTED
                query_type = fixup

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
        # 跨类型（如 "发烧吃什么药" → DISEASE_DRUGS 期望 Disease，但只识别到发热(Symptom)）：
        # 保留已识别实体的**真实类型**，由检索层走"症状→疾病→药品"二跳；
        # 绝不按问题类型的期望类型硬造一个 Disease 实体（那样图谱必然查空）。
        if entity_hints:
            return entity_hints[0]
        candidate = extract_subject_candidate(text, matched)
        return HealthEntity(candidate, subject_type)


__all__ = ["RuleBasedIntentRecognizer"]

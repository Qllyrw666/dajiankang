"""领域枚举：18 类固定问答、实体类型、回答状态、来源与可靠性等级。

对应需求：第 9 章「固定问答类型」、FR-002/003、10.1 宜吃忌吃、FR-023 可靠性、第 12 章容错。
"""

from __future__ import annotations

from enum import Enum


class EntityType(str, Enum):
    """FR-002：系统可能识别的大健康对象。"""

    DISEASE = "disease"
    SYMPTOM = "symptom"
    DRUG = "drug"
    FOOD = "food"
    EXAM = "exam"
    DEPARTMENT = "department"
    MANUFACTURER = "manufacturer"
    UNKNOWN = "unknown"


class FoodRelation(str, Enum):
    """业务规则 10.1：疾病与食品关系的两种语义。"""

    RECOMMENDED = "recommended"
    RESTRICTED = "restricted"


class QueryType(str, Enum):
    """问题类型。前 18 项为需求第 9 章定义的固定问答类型。

    其余为流程控制类型，不计入固定问答数量：
    OPEN_QUESTION（FR-021）、DIRECT_ANSWER（FR-024 简单问题）、
    REJECTED（12.7 非法查询）、UNKNOWN（FR-001 无法识别的兜底）。
    """

    # --- 18 类固定问答 ---
    DISEASE_SYMPTOMS = "disease_symptoms"                    # 1  疾病—症状
    SYMPTOM_DISEASES = "symptom_diseases"                    # 2  症状—疾病
    DISEASE_CAUSE = "disease_cause"                          # 3  疾病—病因
    DISEASE_PREVENTION = "disease_prevention"                # 4  疾病—预防
    DISEASE_TREATMENT_PERIOD = "disease_treatment_period"    # 5  疾病—治疗周期
    DISEASE_TREATMENT = "disease_treatment"                  # 6  疾病—治疗方式
    DISEASE_CURE = "disease_cure"                            # 7  疾病—治愈相关
    DISEASE_SUSCEPTIBLE = "disease_susceptible"              # 8  疾病—易感人群
    DISEASE_DESC = "disease_desc"                            # 9  疾病—描述
    DISEASE_COMPLICATION = "disease_complication"            # 10 疾病—并发症
    DISEASE_AVOID_FOOD = "disease_avoid_food"                # 11 疾病—忌吃食品
    DISEASE_RECOMMENDED_FOOD = "disease_recommended_food"    # 12 疾病—宜吃食品
    FOOD_DISEASES_RESTRICTED = "food_diseases_restricted"    # 13 食品—疾病（限制）
    FOOD_DISEASES_RECOMMENDED = "food_diseases_recommended"  # 14 食品—疾病（推荐）
    DISEASE_DRUGS = "disease_drugs"                          # 15 疾病—药品
    DRUG_DISEASES = "drug_diseases"                          # 16 药品—疾病
    DISEASE_EXAMS = "disease_exams"                          # 17 疾病—检查
    EXAM_DISEASES = "exam_diseases"                          # 18 检查—疾病

    # --- 流程控制类型 ---
    OPEN_QUESTION = "open_question"
    DIRECT_ANSWER = "direct_answer"
    REJECTED = "rejected"
    UNKNOWN = "unknown"

    @property
    def is_fixed(self) -> bool:
        return self in FIXED_QUERY_TYPES

    @property
    def label(self) -> str:
        return QUERY_TYPE_LABELS[self]

    @property
    def subject_type(self) -> EntityType:
        """用户在问题中给出的主体对象类型。"""
        return QUERY_TYPE_SUBJECT.get(self, EntityType.UNKNOWN)

    @property
    def result_type(self) -> EntityType:
        """查询结果应返回的对象类型。"""
        return QUERY_TYPE_RESULT.get(self, EntityType.UNKNOWN)

    @property
    def needs_food_relation(self) -> bool:
        return self in {
            QueryType.DISEASE_AVOID_FOOD,
            QueryType.DISEASE_RECOMMENDED_FOOD,
            QueryType.FOOD_DISEASES_RESTRICTED,
            QueryType.FOOD_DISEASES_RECOMMENDED,
        }


FIXED_QUERY_TYPES: frozenset[QueryType] = frozenset({
    QueryType.DISEASE_SYMPTOMS,
    QueryType.SYMPTOM_DISEASES,
    QueryType.DISEASE_CAUSE,
    QueryType.DISEASE_PREVENTION,
    QueryType.DISEASE_TREATMENT_PERIOD,
    QueryType.DISEASE_TREATMENT,
    QueryType.DISEASE_CURE,
    QueryType.DISEASE_SUSCEPTIBLE,
    QueryType.DISEASE_DESC,
    QueryType.DISEASE_COMPLICATION,
    QueryType.DISEASE_AVOID_FOOD,
    QueryType.DISEASE_RECOMMENDED_FOOD,
    QueryType.FOOD_DISEASES_RESTRICTED,
    QueryType.FOOD_DISEASES_RECOMMENDED,
    QueryType.DISEASE_DRUGS,
    QueryType.DRUG_DISEASES,
    QueryType.DISEASE_EXAMS,
    QueryType.EXAM_DISEASES,
})

QUERY_TYPE_LABELS: dict[QueryType, str] = {
    QueryType.DISEASE_SYMPTOMS: "疾病—症状",
    QueryType.SYMPTOM_DISEASES: "症状—疾病",
    QueryType.DISEASE_CAUSE: "疾病—病因",
    QueryType.DISEASE_PREVENTION: "疾病—预防",
    QueryType.DISEASE_TREATMENT_PERIOD: "疾病—治疗周期",
    QueryType.DISEASE_TREATMENT: "疾病—治疗方式",
    QueryType.DISEASE_CURE: "疾病—治愈相关",
    QueryType.DISEASE_SUSCEPTIBLE: "疾病—易感人群",
    QueryType.DISEASE_DESC: "疾病—描述",
    QueryType.DISEASE_COMPLICATION: "疾病—并发症",
    QueryType.DISEASE_AVOID_FOOD: "疾病—忌吃食品",
    QueryType.DISEASE_RECOMMENDED_FOOD: "疾病—宜吃食品",
    QueryType.FOOD_DISEASES_RESTRICTED: "食品—疾病（限制关系）",
    QueryType.FOOD_DISEASES_RECOMMENDED: "食品—疾病（推荐关系）",
    QueryType.DISEASE_DRUGS: "疾病—药品",
    QueryType.DRUG_DISEASES: "药品—疾病",
    QueryType.DISEASE_EXAMS: "疾病—检查",
    QueryType.EXAM_DISEASES: "检查—疾病",
    QueryType.OPEN_QUESTION: "开放式健康问题",
    QueryType.DIRECT_ANSWER: "简单问题直接回答",
    QueryType.REJECTED: "非法查询（已拦截）",
    QueryType.UNKNOWN: "无法识别的问题",
}

QUERY_TYPE_SUBJECT: dict[QueryType, EntityType] = {
    QueryType.DISEASE_SYMPTOMS: EntityType.DISEASE,
    QueryType.SYMPTOM_DISEASES: EntityType.SYMPTOM,
    QueryType.DISEASE_CAUSE: EntityType.DISEASE,
    QueryType.DISEASE_PREVENTION: EntityType.DISEASE,
    QueryType.DISEASE_TREATMENT_PERIOD: EntityType.DISEASE,
    QueryType.DISEASE_TREATMENT: EntityType.DISEASE,
    QueryType.DISEASE_CURE: EntityType.DISEASE,
    QueryType.DISEASE_SUSCEPTIBLE: EntityType.DISEASE,
    QueryType.DISEASE_DESC: EntityType.DISEASE,
    QueryType.DISEASE_COMPLICATION: EntityType.DISEASE,
    QueryType.DISEASE_AVOID_FOOD: EntityType.DISEASE,
    QueryType.DISEASE_RECOMMENDED_FOOD: EntityType.DISEASE,
    QueryType.FOOD_DISEASES_RESTRICTED: EntityType.FOOD,
    QueryType.FOOD_DISEASES_RECOMMENDED: EntityType.FOOD,
    QueryType.DISEASE_DRUGS: EntityType.DISEASE,
    QueryType.DRUG_DISEASES: EntityType.DRUG,
    QueryType.DISEASE_EXAMS: EntityType.DISEASE,
    QueryType.EXAM_DISEASES: EntityType.EXAM,
}

QUERY_TYPE_RESULT: dict[QueryType, EntityType] = {
    QueryType.DISEASE_SYMPTOMS: EntityType.SYMPTOM,
    QueryType.SYMPTOM_DISEASES: EntityType.DISEASE,
    QueryType.DISEASE_CAUSE: EntityType.DISEASE,
    QueryType.DISEASE_PREVENTION: EntityType.DISEASE,
    QueryType.DISEASE_TREATMENT_PERIOD: EntityType.DISEASE,
    QueryType.DISEASE_TREATMENT: EntityType.DISEASE,
    QueryType.DISEASE_CURE: EntityType.DISEASE,
    QueryType.DISEASE_SUSCEPTIBLE: EntityType.DISEASE,
    QueryType.DISEASE_DESC: EntityType.DISEASE,
    QueryType.DISEASE_COMPLICATION: EntityType.DISEASE,
    QueryType.DISEASE_AVOID_FOOD: EntityType.FOOD,
    QueryType.DISEASE_RECOMMENDED_FOOD: EntityType.FOOD,
    QueryType.FOOD_DISEASES_RESTRICTED: EntityType.DISEASE,
    QueryType.FOOD_DISEASES_RECOMMENDED: EntityType.DISEASE,
    QueryType.DISEASE_DRUGS: EntityType.DRUG,
    QueryType.DRUG_DISEASES: EntityType.DISEASE,
    QueryType.DISEASE_EXAMS: EntityType.EXAM,
    QueryType.EXAM_DISEASES: EntityType.DISEASE,
}

# 10.1 中，食品—疾病的两类查询分别对应的关系语义
FOOD_RELATION_BY_QUERY_TYPE: dict[QueryType, FoodRelation] = {
    QueryType.DISEASE_AVOID_FOOD: FoodRelation.RESTRICTED,
    QueryType.DISEASE_RECOMMENDED_FOOD: FoodRelation.RECOMMENDED,
    QueryType.FOOD_DISEASES_RESTRICTED: FoodRelation.RESTRICTED,
    QueryType.FOOD_DISEASES_RECOMMENDED: FoodRelation.RECOMMENDED,
}


class AnswerStatus(str, Enum):
    """14.13.2：回答状态。接口据此返回可识别状态，不暴露内部异常。"""

    OK = "ok"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    NO_RESULT = "no_result"
    FALLBACK = "fallback"
    SERVICE_UNAVAILABLE = "service_unavailable"
    REJECTED = "rejected"


class SourceType(str, Enum):
    KNOWLEDGE_GRAPH = "knowledge_graph"
    MEDICAL_DOCUMENT = "medical_document"
    LLM_GENERAL = "llm_general"
    TEMPLATE = "template"


class ReliabilityLevel(str, Enum):
    """FR-023 / ACC-018~021：回答依据可靠性。"""

    SUPPORTED = "supported"
    PARTIALLY_SUPPORTED = "partially_supported"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"  # 依据检查失败时不得声称已确认（12.5）


#: 来源类型的中文标签（`GET /api/v1/meta` 反向暴露，前端不再自行硬编码）
SOURCE_TYPE_LABELS: dict[SourceType, str] = {
    SourceType.KNOWLEDGE_GRAPH: "知识图谱",
    SourceType.MEDICAL_DOCUMENT: "医学文献",
    SourceType.LLM_GENERAL: "大模型通用知识",
    SourceType.TEMPLATE: "模板回答",
}

#: 可靠性等级的中文标签；`unknown` 必须表达「未校验」而非「无依据」
RELIABILITY_LABELS: dict[ReliabilityLevel, str] = {
    ReliabilityLevel.SUPPORTED: "有依据",
    ReliabilityLevel.PARTIALLY_SUPPORTED: "部分依据",
    ReliabilityLevel.UNSUPPORTED: "缺少依据",
    ReliabilityLevel.UNKNOWN: "未校验",
}


class DegradeReason(str, Enum):
    """第 12 章容错场景，用于标记降级原因。"""

    NONE = "none"
    KG_UNAVAILABLE = "kg_unavailable"
    DOCUMENT_UNAVAILABLE = "document_unavailable"
    LLM_FAILED = "llm_failed"
    CACHE_UNAVAILABLE = "cache_unavailable"
    RELIABILITY_CHECK_FAILED = "reliability_check_failed"
    EMPTY_RESULT = "empty_result"

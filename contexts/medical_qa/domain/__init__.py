"""领域层：实体、值对象、枚举、端口（仓储接口）与领域规则。纯 Python，零外部依赖。"""

from .enums import (
    FIXED_QUERY_TYPES,
    QUERY_TYPE_LABELS,
    AnswerStatus,
    DegradeReason,
    EntityType,
    FoodRelation,
    QueryType,
    ReliabilityLevel,
    SourceType,
)
from .entities import Answer
from .ports import (
    CachePort,
    DocumentRetrievalPort,
    IntentRecognizerPort,
    KnowledgeGraphPort,
    LlmPort,
    ReliabilityCheckerPort,
)
from .services import RuleBasedIntentRecognizer
from .value_objects import (
    Evidence,
    EvidenceBundle,
    HealthEntity,
    Intent,
    QuerySafety,
    Question,
    ReliabilityResult,
)

__all__ = [
    "FIXED_QUERY_TYPES", "QUERY_TYPE_LABELS",
    "AnswerStatus", "DegradeReason", "EntityType", "FoodRelation",
    "QueryType", "ReliabilityLevel", "SourceType",
    "Answer", "CachePort", "DocumentRetrievalPort", "IntentRecognizerPort",
    "KnowledgeGraphPort", "LlmPort", "ReliabilityCheckerPort",
    "RuleBasedIntentRecognizer",
    "Evidence", "EvidenceBundle", "HealthEntity", "Intent",
    "QuerySafety", "Question", "ReliabilityResult",
]

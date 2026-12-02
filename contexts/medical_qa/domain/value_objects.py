"""领域值对象：问题、大健康实体、意图、证据、证据集合、查询安全判定。

全部为不可变或轻量聚合，不依赖任何框架 / 外部服务。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Mapping

from .enums import (
    EntityType,
    FoodRelation,
    QueryType,
    ReliabilityLevel,
    SourceType,
)

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _normalize_text(value: str) -> str:
    """统一全角/半角空格与不可见控制字符，去除首尾空白。"""
    text = unicodedata.normalize("NFKC", value or "")
    return _CONTROL_CHARS.sub(" ", text).strip()


@dataclass(frozen=True)
class Question:
    """FR-001：用户的自然语言问题（值对象）。"""

    text: str
    max_length: int = 200

    def __post_init__(self) -> None:
        normalized = _normalize_text(self.text)
        if not normalized:
            raise ValueError("问题内容不能为空")
        if len(normalized) > self.max_length:
            raise ValueError(f"问题内容不能超过 {self.max_length} 个字符")
        object.__setattr__(self, "text", normalized)

    @classmethod
    def of(cls, raw: str, max_length: int = 200) -> "Question":
        return cls(text=raw, max_length=max_length)

    @property
    def normalized(self) -> str:
        return self.text

    @property
    def has_control_chars(self) -> bool:
        return bool(_CONTROL_CHARS.search(self.text))


@dataclass(frozen=True)
class HealthEntity:
    """FR-002：识别出的大健康对象。name 为空表示未能识别到具体实体。"""

    name: str
    type: EntityType = EntityType.UNKNOWN
    aliases: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        name = _normalize_text(self.name)
        if len(name) > 100:
            raise ValueError("实体名称过长")
        object.__setattr__(self, "name", name)
        object.__setattr__(
            self,
            "aliases",
            tuple(_normalize_text(a) for a in self.aliases if _normalize_text(a)),
        )

    @property
    def is_identified(self) -> bool:
        return bool(self.name) and self.type is not EntityType.UNKNOWN

    @property
    def display(self) -> str:
        return self.name or "未识别对象"


@dataclass(frozen=True)
class Intent:
    """FR-002/003：问题理解结果（对象 + 意图 + 类型）。"""

    query_type: QueryType
    subject: HealthEntity
    food_relation: FoodRelation = FoodRelation.RECOMMENDED
    confidence: float = 1.0
    raw_question: str = ""

    def __post_init__(self) -> None:
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence 必须在 0~1 之间")
        # 允许默认的推荐关系（业务规则 10.1.2）；限制语义由 rules.food_relation_from 显式判定

    @property
    def is_fixed(self) -> bool:
        return self.query_type.is_fixed

    @property
    def needs_food_relation(self) -> bool:
        return self.query_type.needs_food_relation

    @property
    def expected_result_type(self) -> EntityType:
        return self.query_type.result_type

    def with_subject(self, subject: HealthEntity) -> "Intent":
        return Intent(
            query_type=self.query_type,
            subject=subject,
            food_relation=self.food_relation,
            confidence=self.confidence,
            raw_question=self.raw_question,
        )


@dataclass(frozen=True)
class Evidence:
    """一条可追溯依据。14.8：引用医学资料时保留来源与定位信息。"""

    content: str
    source_type: SourceType
    source_name: str = ""
    locator: str = ""
    score: float = 0.0
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        content = _normalize_text(self.content)
        if not content:
            raise ValueError("依据内容不能为空")
        object.__setattr__(self, "content", content)
        object.__setattr__(self, "score", float(self.score))

    @property
    def is_traceable(self) -> bool:
        return bool(self.source_name)


@dataclass
class EvidenceBundle:
    """证据集合（可变聚合）。FR-022：支持多来源综合。"""

    items: list[Evidence] = field(default_factory=list)

    def add(self, evidence: Evidence) -> None:
        self.items.append(evidence)

    def extend(self, evidences: list[Evidence]) -> None:
        self.items.extend(evidences)

    @property
    def is_empty(self) -> bool:
        return not self.items

    def is_sufficient(self, min_items: int = 1) -> bool:
        return len(self.items) >= min_items

    def by_source(self, source_type: SourceType) -> list[Evidence]:
        return [e for e in self.items if e.source_type is source_type]

    @property
    def source_types(self) -> set[SourceType]:
        return {e.source_type for e in self.items}

    @property
    def distinct_source_count(self) -> int:
        return len(self.source_types)

    def top(self, n: int) -> list[Evidence]:
        return sorted(self.items, key=lambda e: e.score, reverse=True)[:n]

    def __len__(self) -> int:
        return len(self.items)


@dataclass(frozen=True)
class QuerySafety:
    """12.7 / 13.1 / 13.2：查询安全判定结果。"""

    allowed: bool
    reason_code: str = ""
    user_message: str = ""

    @property
    def is_rejected(self) -> bool:
        return not self.allowed


@dataclass(frozen=True)
class ReliabilityResult:
    """FR-023：回答依据检查结果。"""

    level: ReliabilityLevel
    supported_claims: int = 0
    total_claims: int = 0
    note: str = ""

    @property
    def checked(self) -> bool:
        return self.level is not ReliabilityLevel.UNKNOWN

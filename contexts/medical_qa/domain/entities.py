"""领域实体：Answer（回答聚合根）。

对应：14.13.2 响应（回答内容 / 回答状态 / 提示）、10.3 信息不足规则、
10.4 / 15 大健康咨询边界、FR-023 可靠性提示、FR-026/027 备用回答、12.5 依据检查失败。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .enums import (
    AnswerStatus,
    DegradeReason,
    QueryType,
    ReliabilityLevel,
    SourceType,
)
from .value_objects import EvidenceBundle

HEALTH_DISCLAIMER = (
    "本回答仅为大健康信息参考，不构成诊断或治疗方案，不能替代医生；"
    "涉及用药、诊疗决策请咨询专业医师。"
)
INSUFFICIENT_EVIDENCE_NOTICE = (
    "现有资料中未找到充分依据，以下内容仅供参考，不作为确定事实。"
)
SERVICE_UNAVAILABLE_TEXT = "服务暂时不可用，请稍后重试或联系系统维护人员。"
REJECTED_TEXT = "该问题包含不被允许的操作请求，系统已拒绝执行。"
NO_RESULT_TEXT = "当前知识库中未检索到与您问题直接相关的信息，暂无足够依据作答。"


@dataclass
class Answer:
    """回答聚合根。接口层只暴露本对象的字段，不暴露内部异常与实现细节。"""

    text: str
    status: AnswerStatus
    evidence: EvidenceBundle = field(default_factory=EvidenceBundle)
    reliability: ReliabilityLevel = ReliabilityLevel.UNKNOWN
    notices: list[str] = field(default_factory=list)
    disclaimer: str = HEALTH_DISCLAIMER
    degraded: bool = False
    degrade_reason: DegradeReason = DegradeReason.NONE
    query_type: QueryType | None = None

    def add_notice(self, notice: str) -> None:
        if notice and notice not in self.notices:
            self.notices.append(notice)

    @property
    def has_direct_support(self) -> bool:
        return (
            not self.evidence.is_empty
            and self.reliability in (ReliabilityLevel.SUPPORTED, ReliabilityLevel.PARTIALLY_SUPPORTED)
        )

    @property
    def is_user_facing_failure(self) -> bool:
        return self.status in (
            AnswerStatus.SERVICE_UNAVAILABLE,
            AnswerStatus.REJECTED,
        )

    def render(self) -> str:
        """组织成用户可读文本：回答 + 提示 + 健康咨询边界（NFR-USE-02/03）。"""
        parts = [self.text.strip()]
        parts.extend(f"提示：{n}" for n in self.notices)
        if self.disclaimer:
            parts.append(self.disclaimer)
        return "\n\n".join(p for p in parts if p)

    def to_public_dict(self) -> dict:
        """14.13.2 响应体：不含内部模块名、堆栈、查询语句、密钥。"""
        return {
            "answer": self.render(),
            "status": self.status.value,
            "reliability": self.reliability.value,
            "notices": list(self.notices),
            "query_type": self.query_type.value if self.query_type else None,
            "evidence_count": len(self.evidence),
            "sources": sorted(s.value for s in self.evidence.source_types),
            "degraded": self.degraded,
        }

    # --- 工厂方法：统一各状态下的回答构造，避免调用方遗漏提示 ---
    @classmethod
    def success(
        cls,
        text: str,
        evidence: EvidenceBundle | None = None,
        query_type: QueryType | None = None,
        reliability: ReliabilityLevel = ReliabilityLevel.SUPPORTED,
    ) -> "Answer":
        return cls(
            text=text,
            status=AnswerStatus.OK,
            evidence=evidence or EvidenceBundle(),
            reliability=reliability,
            query_type=query_type,
        )

    @classmethod
    def insufficient(
        cls,
        text: str,
        evidence: EvidenceBundle | None = None,
        query_type: QueryType | None = None,
    ) -> "Answer":
        answer = cls(
            text=text,
            status=AnswerStatus.INSUFFICIENT_EVIDENCE,
            evidence=evidence or EvidenceBundle(),
            reliability=ReliabilityLevel.UNSUPPORTED,
            query_type=query_type,
        )
        answer.add_notice(INSUFFICIENT_EVIDENCE_NOTICE)
        return answer

    @classmethod
    def no_result(cls, query_type: QueryType | None = None) -> "Answer":
        """空结果：正文已明确"未检索到直接相关信息"，不再叠一条同义提示。

        ``NO_RESULT_TEXT`` 与 ``INSUFFICIENT_EVIDENCE_NOTICE`` 说的是同一件事，
        两句都出现会让用户看到"未检索到…"+"现有资料中未找到充分依据…"的重复话术。
        安全边界仍由 ``disclaimer`` 保留。
        """
        return cls(
            text=NO_RESULT_TEXT,
            status=AnswerStatus.NO_RESULT,
            reliability=ReliabilityLevel.UNSUPPORTED,
            query_type=query_type,
        )

    @classmethod
    def fallback(
        cls,
        text: str,
        reason: DegradeReason = DegradeReason.LLM_FAILED,
        evidence: EvidenceBundle | None = None,
        query_type: QueryType | None = None,
    ) -> "Answer":
        return cls(
            text=text,
            status=AnswerStatus.FALLBACK,
            evidence=evidence or EvidenceBundle(),
            reliability=ReliabilityLevel.UNKNOWN,
            degraded=True,
            degrade_reason=reason,
            query_type=query_type,
        )

    @classmethod
    def unavailable(cls) -> "Answer":
        return cls(
            text=SERVICE_UNAVAILABLE_TEXT,
            status=AnswerStatus.SERVICE_UNAVAILABLE,
            reliability=ReliabilityLevel.UNKNOWN,
            degraded=True,
            degrade_reason=DegradeReason.LLM_FAILED,
        )

    @classmethod
    def rejected(cls) -> "Answer":
        return cls(text=REJECTED_TEXT, status=AnswerStatus.REJECTED)


__all__ = [
    "Answer",
    "HEALTH_DISCLAIMER",
    "INSUFFICIENT_EVIDENCE_NOTICE",
    "SERVICE_UNAVAILABLE_TEXT",
    "REJECTED_TEXT",
    "NO_RESULT_TEXT",
    "SourceType",
]

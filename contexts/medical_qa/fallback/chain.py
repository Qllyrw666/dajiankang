"""S5：降级链与模板回答（FR-026 / FR-027 / 第 12 章 / ACC-022~027）。

职责：把状态图的中间结果（意图 / 证据 / 生成文本 / 故障标记 / 可靠性）
统一收敛为一个用户可见的 ``Answer``。

覆盖的容错场景：
- 12.1 知识服务不可用 → 仍可用文献 / 已知证据回答，或明确服务提示；
- 12.2 资料查询失败 → 尝试其他来源，不伪造查询结果；
- 12.3 回答生成失败 → 模板回答（备用处理方式），仍失败则服务提示；
- 12.4 缓存故障 → 完全不影响问答（缓存层已吞异常，此处不产生降级标记）；
- 12.5 依据检查失败 → ``UNKNOWN``，不得声称已确认；
- 12.6 空结果 → 不虚构，明确告知无足够依据；
- 12.7 非法查询 → 直接拒绝；
- FR-027：任何分支都不暴露内部异常、堆栈、模块名、查询语句或密钥。

分层：只依赖 domain，不 import infrastructure / langgraph。
"""

from __future__ import annotations

from collections.abc import Sequence

from contexts.medical_qa.domain.enums import (
    AnswerStatus,
    DegradeReason,
    QueryType,
    ReliabilityLevel,
    SourceType,
)
from contexts.medical_qa.domain.entities import (
    INSUFFICIENT_EVIDENCE_NOTICE,
    NO_RESULT_TEXT,
    SERVICE_UNAVAILABLE_TEXT,
    Answer,
)
from contexts.medical_qa.domain.evidence_labels import locator_label
from contexts.medical_qa.domain.value_objects import EvidenceBundle, Intent

# 多个降级原因同时出现时，取对外最相关的一个（越靠前优先级越高）
_REASON_PRIORITY: tuple[DegradeReason, ...] = (
    DegradeReason.LLM_FAILED,
    DegradeReason.KG_UNAVAILABLE,
    DegradeReason.DOCUMENT_UNAVAILABLE,
    DegradeReason.RELIABILITY_CHECK_FAILED,
    DegradeReason.EMPTY_RESULT,
    DegradeReason.CACHE_UNAVAILABLE,
    DegradeReason.NONE,
)

_DEGRADE_NOTICES: dict[DegradeReason, str] = {
    DegradeReason.KG_UNAVAILABLE: "部分知识服务暂时不可用，已改用其他可用资料作答。",
    DegradeReason.DOCUMENT_UNAVAILABLE: "部分资料查询暂时不可用，已改用其他可用信息作答。",
    DegradeReason.LLM_FAILED: "已启用备用回答方式，内容仅供参考。",
    DegradeReason.EMPTY_RESULT: "未检索到充分依据，以下仅供参考。",
    DegradeReason.RELIABILITY_CHECK_FAILED: "回答依据检查未完成，内容仅供参考。",
    DegradeReason.CACHE_UNAVAILABLE: "",
}

_MAX_TEMPLATE_ITEMS = 5
_MAX_ITEM_CHARS = 80


def template_answer(intent: Intent, evidence: EvidenceBundle) -> str:
    """FR-026 备用处理：把已有证据整理成中文模板回答（不虚构、不引入外部知识）。"""
    items = evidence.top(_MAX_TEMPLATE_ITEMS)
    lines: list[str] = []
    subject = intent.subject.display
    label = intent.query_type.label
    lines.append(f"关于「{subject}」的{label}，现有资料中可查到以下信息：")
    for i, item in enumerate(items, 1):
        content = " ".join(str(item.content).split())
        if len(content) > _MAX_ITEM_CHARS:
            content = content[:_MAX_ITEM_CHARS] + "…"
        # F3：模板降级同样保留关系语义，避免「忌吃」类依据退化成裸词条
        locator = locator_label(item.locator)
        prefix = f"（{locator}）" if locator else ""
        lines.append(f"{i}. {prefix}{content}")
    kg_count = len(evidence.by_source(SourceType.KNOWLEDGE_GRAPH))
    doc_count = len(evidence.by_source(SourceType.MEDICAL_DOCUMENT))
    sources = []
    if kg_count:
        sources.append("知识图谱")
    if doc_count:
        sources.append("医学文献")
    if sources:
        lines.append(f"以上信息来自{'与'.join(sources)}，供参考。")
    return "\n".join(lines)


def primary_reason(reasons: Sequence[DegradeReason]) -> DegradeReason:
    for reason in _REASON_PRIORITY:
        if reason in reasons and reason is not DegradeReason.NONE:
            return reason
    return DegradeReason.NONE


class FallbackChain:
    """把状态收敛为最终 ``Answer``；所有分支的用户可见文本均为固定文案或证据整理。"""

    def __init__(self, health_disclaimer: str = "", insufficient_notice: str = "") -> None:
        self._health_disclaimer = health_disclaimer
        self._insufficient_notice = insufficient_notice or INSUFFICIENT_EVIDENCE_NOTICE

    def assemble(
        self,
        *,
        intent: Intent,
        evidence: EvidenceBundle,
        generated_text: str = "",
        reliability: ReliabilityLevel = ReliabilityLevel.UNKNOWN,
        degrade_reasons: Sequence[DegradeReason] = (),
        cache_hit: bool = False,
    ) -> Answer:
        """统一出口：拒绝 / 无依据 / 依据不足 / 模板降级 / 正常回答。"""
        reasons = [r for r in degrade_reasons if r is not DegradeReason.NONE]
        reason = primary_reason(reasons)

        # 12.7 非法查询：最高优先级，直接拒绝，不查、不生成
        if intent.query_type is QueryType.REJECTED:
            return Answer.rejected()

        qt = intent.query_type

        # 12.6 空结果：绝不虚构
        if evidence.is_empty and not generated_text.strip():
            answer = Answer.no_result(query_type=qt)
            self._apply_disclaimer(answer)
            if reason is not DegradeReason.NONE:
                answer.degraded = True
                answer.degrade_reason = reason
                notice = _DEGRADE_NOTICES.get(reason, "")
                if notice:
                    answer.add_notice(notice)
            return answer

        # 12.3 生成失败但有证据 → 模板回答（备用处理方式）
        if not generated_text.strip():
            answer = Answer.fallback(
                template_answer(intent, evidence),
                reason=DegradeReason.LLM_FAILED,
                evidence=evidence,
                query_type=qt,
            )
            answer.reliability = reliability
        else:
            # FR-023：依据不足时不得写成确定事实
            if reliability in (ReliabilityLevel.UNSUPPORTED, ReliabilityLevel.UNKNOWN):
                answer = Answer.insufficient(generated_text, evidence=evidence, query_type=qt)
                answer.reliability = reliability
            else:
                answer = Answer.success(
                    generated_text, evidence=evidence, query_type=qt, reliability=reliability
                )

        # 叠加降级标记与用户可见提示（不暴露内部异常）
        if reason is not DegradeReason.NONE:
            answer.degraded = True
            answer.degrade_reason = reason
            notice = _DEGRADE_NOTICES.get(reason, "")
            if notice:
                answer.add_notice(notice)
        if reliability is ReliabilityLevel.UNKNOWN and reason is DegradeReason.RELIABILITY_CHECK_FAILED:
            answer.add_notice(_DEGRADE_NOTICES[DegradeReason.RELIABILITY_CHECK_FAILED])
        if reason is DegradeReason.EMPTY_RESULT:
            answer.add_notice(self._insufficient_notice)

        self._apply_disclaimer(answer)
        return answer

    def service_unavailable(self, reason: DegradeReason = DegradeReason.LLM_FAILED) -> Answer:
        """兜底中的兜底：任何未预期异常都只返回固定服务提示（FR-027）。"""
        answer = Answer(
            text=SERVICE_UNAVAILABLE_TEXT,
            status=AnswerStatus.SERVICE_UNAVAILABLE,
            reliability=ReliabilityLevel.UNKNOWN,
            degraded=True,
            degrade_reason=reason,
        )
        self._apply_disclaimer(answer)
        return answer

    def no_result(self, query_type: QueryType | None = None) -> Answer:
        answer = Answer.no_result(query_type=query_type)
        self._apply_disclaimer(answer)
        return answer

    def rejected(self) -> Answer:
        answer = Answer.rejected()
        self._apply_disclaimer(answer)
        return answer

    def _apply_disclaimer(self, answer: Answer) -> None:
        if self._health_disclaimer:
            answer.disclaimer = self._health_disclaimer
        if self._insufficient_notice and answer.status is AnswerStatus.INSUFFICIENT_EVIDENCE:
            answer.add_notice(self._insufficient_notice)


__all__ = [
    "FallbackChain",
    "template_answer",
    "primary_reason",
    "NO_RESULT_TEXT",
]

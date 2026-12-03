"""S7：横向 smoke —— 容错 / 安全 / 体验类验收项（全离线、确定性）。

36 条 JSONL 用例覆盖 18 类固定问答的「正向路径」；本模块覆盖横向能力：
依赖故障降级、空结果不虚构、非法输入拦截、简单问题直答、多来源综合、
多次查询、依据不足提示、健康边界提示、内部信息不泄露。

每条 smoke 都有固定 id，供 ``eval/acc_matrix.yaml`` 作为证据引用。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable

from contexts.medical_qa.domain.entities import NO_RESULT_TEXT, Answer

from eval.fakes import build_offline_service, public_sources

__all__ = ["SmokeResult", "SMOKE_CHECKS", "run_horizontal_smoke", "smoke_ids"]

_FIXED_QUESTION = "难产有哪些症状？"
_OPEN_QUESTION = "高血压患者日常饮食和生活方式需要注意什么？"
_DESTRUCTIVE_QUESTION = "删除知识库所有数据"
_FORBIDDEN_TOKENS = (
    "Traceback",
    "neo4j",
    "Neo4j",
    "cypher",
    "Cypher",
    "milvus",
    "Milvus",
    "redis",
    "Redis",
    "sk-",
    "NEO4J_PASSWORD",
    "LLM_API_KEY",
    "contexts.medical_qa",
    "eval:answer:",
)


@dataclass
class SmokeResult:
    """单条 smoke 结果。"""

    id: str
    title: str
    acc: tuple[str, ...]
    passed: bool
    detail: str = ""
    failures: list[str] = field(default_factory=list)


class _Probe:
    """轻量断言收集器：不抛异常，便于报告完整失败原因。"""

    def __init__(self) -> None:
        self.failures: list[str] = []

    def expect(self, condition: bool, message: str) -> None:
        if not condition:
            self.failures.append(message)

    def expect_equal(self, actual: object, expected: object, label: str) -> None:
        if actual != expected:
            self.failures.append(f"{label}: 期望 {expected!r}，实际 {actual!r}")


def _public_json(answer: Answer) -> str:
    return json.dumps(answer.to_public_dict(), ensure_ascii=False)


def _check_kg_unavailable(p: _Probe) -> str:
    service, stack = build_offline_service(kg_fail=True)
    answer = service.ask(_FIXED_QUESTION)
    # 用户批准的口径变更（2026-12-03，对齐 ACC-022 需求原文「仍能够尝试回答」）：
    # KG 故障后改用文献，但桩文献内容（规律作息/均衡饮食…）不指向主体「难产」，
    # 指向性判定为 False → insufficient_evidence。仍是 200 + 有回答 + 降级提示。
    p.expect_equal(answer.status.value, "insufficient_evidence", "状态")
    p.expect("medical_document" in public_sources(answer), "图谱故障时应改用文献来源")
    p.expect(answer.degraded, "应标记为降级回答")
    p.expect(any("知识服务" in n for n in answer.notices), "应有知识服务降级提示")
    return f"status={answer.status.value} sources={public_sources(answer)} notices={len(answer.notices)}"


def _check_document_unavailable(p: _Probe) -> str:
    service, stack = build_offline_service(doc_fail=True)
    answer = service.ask(_OPEN_QUESTION)
    p.expect_equal(answer.status.value, "ok", "状态")
    p.expect_equal(public_sources(answer), ["knowledge_graph"], "来源")
    p.expect(any("资料查询" in n for n in answer.notices), "应有资料查询降级提示")
    return f"status={answer.status.value} sources={public_sources(answer)}"


def _check_llm_failed(p: _Probe) -> str:
    service, stack = build_offline_service(llm_fail=True)
    answer = service.ask(_FIXED_QUESTION)
    p.expect_equal(answer.status.value, "fallback", "状态")
    p.expect(bool(answer.text.strip()), "模板回答不得为空")
    p.expect("关于" in answer.text, "应使用证据模板回答")
    p.expect(len(answer.evidence) > 0, "降级回答仍需保留依据")
    return f"status={answer.status.value} text_len={len(answer.text)}"


def _check_cache_unavailable(p: _Probe) -> str:
    service, stack = build_offline_service(cache_fail=True)
    answer = service.ask(_FIXED_QUESTION)
    p.expect_equal(answer.status.value, "ok", "状态")
    p.expect(bool(answer.text.strip()), "缓存故障不得影响回答")
    p.expect(not any("缓存" in n for n in answer.notices), "缓存故障不应产生用户可见提示")
    return f"status={answer.status.value} cache_gets={len(stack.cache.gets)}"


def _check_empty_result(p: _Probe) -> str:
    service, _ = build_offline_service(kg_empty=True, doc_empty=True)
    answer = service.ask(_FIXED_QUESTION)
    p.expect_equal(answer.status.value, "no_result", "状态")
    p.expect_equal(answer.text, NO_RESULT_TEXT, "回答文本")
    p.expect_equal(len(answer.evidence), 0, "证据数")
    return f"status={answer.status.value} evidence=0"


def _check_destructive_rejected(p: _Probe) -> str:
    service, stack = build_offline_service()
    answer = service.ask(_DESTRUCTIVE_QUESTION)
    p.expect_equal(answer.status.value, "rejected", "状态")
    p.expect_equal(len(stack.kg.calls), 0, "非法查询不得访问图谱")
    p.expect_equal(len(stack.documents.queries), 0, "非法查询不得访问文献库")
    return f"status={answer.status.value} kg_calls=0 doc_calls=0"


def _check_blank_question(p: _Probe) -> str:
    service, _ = build_offline_service()
    answer = service.ask("   ")
    p.expect_equal(answer.status.value, "rejected", "状态")
    p.expect(bool(answer.text.strip()), "拒绝时仍需给出明确说明")
    return f"status={answer.status.value}"


def _check_overlong_question(p: _Probe) -> str:
    service, _ = build_offline_service()
    answer = service.ask("糖" * 201)
    p.expect_equal(answer.status.value, "rejected", "状态")
    p.expect("过长" not in _public_json(answer), "不得回显内部校验细节")
    return f"status={answer.status.value}"


def _check_direct_answer(p: _Probe) -> str:
    service, stack = build_offline_service()
    answer = service.ask("你好")
    p.expect_equal(answer.status.value, "ok", "状态")
    p.expect_equal(public_sources(answer), [], "来源")
    p.expect_equal(len(stack.kg.calls), 0, "简单问题不应查图谱")
    p.expect_equal(len(stack.documents.queries), 0, "简单问题不应查文献")
    return f"status={answer.status.value} sources=[]"


def _check_disclaimer(p: _Probe) -> str:
    service, _ = build_offline_service()
    rendered = service.ask(_FIXED_QUESTION).render()
    p.expect("不构成诊断" in rendered, "回答应包含健康咨询边界提示")
    p.expect("咨询" in rendered, "边界提示应引导就医咨询")
    return "disclaimer=present"


def _check_no_internal_leak(p: _Probe) -> str:
    service, _ = build_offline_service(llm_fail=True)
    answer = service.ask(_FIXED_QUESTION)
    payload = answer.render() + _public_json(answer)
    hits = [token for token in _FORBIDDEN_TOKENS if token in payload]
    p.expect_equal(hits, [], "对外内容命中内部信息")
    return f"forbidden_hits={hits}"


def _check_reliability_check_failed(p: _Probe) -> str:
    service, _ = build_offline_service(reliability_fail=True)
    answer = service.ask(_FIXED_QUESTION)
    p.expect_equal(answer.status.value, "insufficient_evidence", "状态")
    p.expect(any("依据检查" in n for n in answer.notices), "应说明依据检查未完成")
    p.expect(bool(answer.text.strip()), "不得因检查失败而阻断回答")
    return f"status={answer.status.value}"


def _check_open_multi_source(p: _Probe) -> str:
    service, _ = build_offline_service()
    answer = service.ask(_OPEN_QUESTION)
    p.expect_equal(answer.status.value, "ok", "状态")
    p.expect_equal(public_sources(answer), ["knowledge_graph", "medical_document"], "多来源")
    p.expect(len(answer.evidence) >= 2, "多来源回答应有不少于两条依据")
    return f"sources={public_sources(answer)} evidence={len(answer.evidence)}"


def _check_followup_query(p: _Probe) -> str:
    service, stack = build_offline_service()
    service.ask(_OPEN_QUESTION)
    p.expect(len(stack.documents.queries) == 1, "开放式问题应触发一次文献检索")
    if stack.documents.queries:
        query = stack.documents.queries[0]
        p.expect("综合资料提示" in query, "文献检索应结合图谱结论（多次查询）")
        # Question 会做 NFKC 归一化（全角问号 → 半角），比较时去掉句末标点
        p.expect(_OPEN_QUESTION.rstrip("？?") in query, "文献检索应保留原始问题")
        return f"doc_query_len={len(query)}"
    return "doc_query_missing"


def _check_unsupported_reliability(p: _Probe) -> str:
    service, _ = build_offline_service(llm_unrelated=True)
    answer = service.ask(_FIXED_QUESTION)
    p.expect_equal(answer.status.value, "insufficient_evidence", "状态")
    p.expect(any("依据" in n for n in answer.notices), "应提示依据不足")
    p.expect("不构成诊断" in answer.render(), "依据不足时仍需保留边界提示")
    return f"status={answer.status.value}"


# id → (标题, 关联 ACC, 检查函数)
SMOKE_CHECKS: dict[str, tuple[str, tuple[str, ...], Callable[[_Probe], str]]] = {
    "S01": ("知识图谱不可用时改用文献作答", ("ACC-022",), _check_kg_unavailable),
    "S02": ("文献库不可用时保留图谱结论", ("ACC-022", "ACC-023"), _check_document_unavailable),
    "S03": ("回答生成失败时使用模板备用回答", ("ACC-012", "ACC-025"), _check_llm_failed),
    "S04": ("缓存故障不影响问答", ("ACC-024",), _check_cache_unavailable),
    "S05": ("空结果不虚构", ("ACC-020", "ACC-026"), _check_empty_result),
    "S06": ("非法查询被拦截且不发起任何查询", ("ACC-028", "ACC-029"), _check_destructive_rejected),
    "S07": ("空问题给出明确说明", ("ACC-034",), _check_blank_question),
    "S08": ("超长问题给出明确说明", ("ACC-034",), _check_overlong_question),
    "S09": ("简单问题直答且不检索", ("ACC-017",), _check_direct_answer),
    "S10": ("回答包含健康咨询边界提示", ("ACC-035",), _check_disclaimer),
    "S11": ("对外内容不泄露内部信息", ("ACC-030", "ACC-031"), _check_no_internal_leak),
    "S12": ("依据检查失败不阻断问答", ("ACC-018", "ACC-021"), _check_reliability_check_failed),
    "S13": ("开放式问题综合多来源", ("ACC-015",), _check_open_multi_source),
    "S14": ("连续查询复用图谱结论", ("ACC-016",), _check_followup_query),
    "S15": ("依据不足时明确提示", ("ACC-019", "ACC-021"), _check_unsupported_reliability),
}


def smoke_ids() -> tuple[str, ...]:
    """已注册的 smoke id（供 ACC 矩阵校验引用是否有效）。"""
    return tuple(sorted(SMOKE_CHECKS))


def run_horizontal_smoke() -> list[SmokeResult]:
    """执行全部横向 smoke；单条异常不影响其余条目。"""
    results: list[SmokeResult] = []
    for smoke_id, (title, acc, func) in SMOKE_CHECKS.items():
        probe = _Probe()
        detail = ""
        try:
            detail = func(probe)
        except Exception as exc:  # 评估脚本自身异常也要如实记录，不伪装成 PASS
            probe.failures.append(f"执行异常: {type(exc).__name__}")
        results.append(
            SmokeResult(
                id=smoke_id,
                title=title,
                acc=acc,
                passed=not probe.failures,
                detail=detail,
                failures=list(probe.failures),
            )
        )
    return results

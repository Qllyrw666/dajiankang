"""S8a：证据缺口闸门（与 ``aspect_missing`` 同构，产出**回答文本**而不是只产标记）。

为什么必须产文本（v4 评审结论）：
``FallbackChain.assemble`` 在 ``generated_text`` 为空时直接走
``Answer.fallback(template_answer(...), reason=LLM_FAILED)`` → ``status=fallback``、
``degraded=True``；而 ``insufficient_evidence`` 只在**有非空文本**时由
``Answer.insufficient`` 给出。闸门若只返回 "跳过 LLM"，用户看到的是"服务降级"，
而不是"这类信息未收录"。

因此本模块只做两件事：
1. 给出确定性的"未收录"话术（不含任何内部术语）；
2. 提供 ``refused`` 判定，供 ``reliability_check`` 把这类回答标成 UNSUPPORTED。

注意：``aspect_missing`` 的既有逻辑仍留在 ``generate`` 内（行为逐字节不变），
等 S8b 的 Agent 也要共用时再统一抽取——现在不动它是为了零回归。
"""

from __future__ import annotations

from contexts.medical_qa.application.chain_rules import CHAIN_LABELS

__all__ = [
    "CHAIN_PARTIAL_FLAG",
    "refused_by_gate",
    "chain_partial_text",
]

#: 链第二跳一条都没拿到；**不得**写入 degrade_reasons（否则 degraded=true，
#: 把"该类信息未收录"污染成"服务降级"）
CHAIN_PARTIAL_FLAG = "chain_partial"


def refused_by_gate(flags: object) -> bool:
    """本次回答是否由"证据缺口闸门"拦下（不是生成失败，也不是依赖故障）。"""
    return CHAIN_PARTIAL_FLAG in {str(f) for f in (flags or ())}


def chain_partial_text(subject: str, chain_key: str) -> str:
    """链半成功时的确定性话术：只讲"没查到"，不猜、不换话题。"""
    name = (subject or "该对象").strip() or "该对象"
    label = CHAIN_LABELS.get((chain_key or "").strip(), "关联信息")
    return (
        f"现有资料未收录「{name}」的{label}。"
        "如需进一步判断，建议咨询专业人员并结合具体情况评估。"
    )

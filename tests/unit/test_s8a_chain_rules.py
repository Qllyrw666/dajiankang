"""S8a：组合链检测规则（纯函数，零 IO）。

覆盖 v4 评审的三条硬要求：
1. 共现而非单词——"感冒吃什么药"必须**不**触发链（否则与 18 类抢权，黄金集翻转）；
2. 主体类型决定链——「感冒看什么科」是单跳科室（STRONG aspect），不是链 3；
3. 多问句降级——链只答一条链路，句中有第二问就退回开放问答。
"""

from __future__ import annotations

import pytest

from contexts.medical_qa.application.chain_rules import (
    CHAIN_COMPLICATION_SYMPTOMS,
    CHAIN_DRUG_TO_OTHER_DISEASES,
    CHAIN_SYMPTOM_DISEASE_DEPARTMENT,
    chain_flag,
    chain_of_flags,
    detect_chain,
)
from contexts.medical_qa.domain.enums import EntityType

DISEASE = EntityType.DISEASE
SYMPTOM = EntityType.SYMPTOM


@pytest.mark.parametrize(
    ("text", "subject_type", "expected"),
    [
        # --- 链 1：疾病 → 药 → 其他病（共现才认）---
        ("感冒的常用药，这些药还能治哪些病？", DISEASE, CHAIN_DRUG_TO_OTHER_DISEASES),
        ("高血压吃什么药，还能用于其他疾病吗", DISEASE, CHAIN_DRUG_TO_OTHER_DISEASES),
        # 只有"药"这一面，没有第二跳问法 → 保持 18 类
        ("感冒吃什么药", DISEASE, ""),
        ("感冒的常用药有哪些", DISEASE, ""),
        # --- 链 2：疾病 → 并发症 → 症状 ---
        ("高血压的并发症分别有什么症状？", DISEASE, CHAIN_COMPLICATION_SYMPTOMS),
        ("糖尿病的合并症会有哪些表现", DISEASE, CHAIN_COMPLICATION_SYMPTOMS),
        # 只有并发症这一面 → 18 类疾病—并发症
        ("高血压有什么并发症", DISEASE, ""),
        # --- 链 3：症状 → 疾病 → 科室（必须主体是症状）---
        ("最近总头痛，该挂什么科", SYMPTOM, CHAIN_SYMPTOM_DISEASE_DEPARTMENT),
        # 主体是疾病时，"看什么科"是单跳 STRONG aspect，不能误判成链
        ("感冒看什么科", DISEASE, ""),
        # --- 多问句降级 ---
        ("感冒的常用药还能治哪些病？那要不要忌口？", DISEASE, ""),
        # --- 主体未识别 / 空文本 ---
        ("", DISEASE, ""),
        ("常用药还能治哪些病", EntityType.UNKNOWN, ""),
    ],
)
def test_detect_chain(text: str, subject_type: EntityType, expected: str) -> None:
    assert detect_chain(text, subject_type) == expected


def test_chain_flag_roundtrip() -> None:
    flag = chain_flag(CHAIN_DRUG_TO_OTHER_DISEASES)
    assert flag.startswith("chain:")
    assert chain_of_flags(["aspect:drugs", flag]) == CHAIN_DRUG_TO_OTHER_DISEASES
    assert chain_of_flags(["aspect:drugs"]) == ""
    assert chain_of_flags(None) == ""
    assert chain_flag("") == ""

"""F1：证据指向性判定（纯领域规则，零 IO、零外部依赖）。

问题背景：``EvidenceCoverageReliabilityChecker`` 只比较「回答文本 ↔ 证据文本」的字符
二元组覆盖率，因此「问量子纠缠综合征、召回代谢综合征文献、回答里大段转述这些文献」
会拿到高覆盖率并判为 ``PARTIALLY_SUPPORTED`` → ``status=ok``，属于「无结果却报成功」。

本模块只回答一个问题：这批证据里**是否至少有一条真正指向问题主体**。

判定顺序（保守优先）：
1. 主体未识别（名称为空）或证据为空 → 不做判断，返回 ``True``，避免误杀；
2. 任一证据 ``metadata["entity"]`` 命中主体名/别名 → ``True``。
   这是图谱证据的主判据：图谱证据的 ``content`` 是裸词条（如「腐竹」），
   主体名只存在于 ``metadata["entity"]``，只看 content 会全量误杀；
3. 任一证据 ``content`` 含主体全名 → ``True``（文献证据走这条）；
4. 任一证据 ``content`` 含显式别名（长度 ≥ 2）→ ``True``。

**禁止对主体名做任意 2 字切窗**：例如「量子纠缠综合征」切出「合征」会命中
「代谢综合征」文献，等于没修。本函数只使用主体全名与 ``HealthEntity.aliases``
显式声明的别名（当前实体解析器不产出别名，属预留通道）。
"""

from __future__ import annotations

import unicodedata

from .enums import SourceType
from .value_objects import EvidenceBundle, HealthEntity

__all__ = ["evidence_targets_subject"]

# 别名过短（单字）几乎必然误命中，直接丢弃
_MIN_ALIAS_LENGTH = 2


def _nfkc(text: str) -> str:
    """全角/半角归一（与 ``HealthEntity`` / ``Question`` 同一口径）。

    为什么必须归一：``HealthEntity`` 构造时做 NFKC，主体名变成半角
    「白细胞计数(WBC)」；而图谱适配器把**图谱原始名**写进 ``metadata["entity"]``
    （全角「白细胞计数（WBC）」，见 ``test_s4_knowledge_graph`` 的契约断言），
    原样比较必然不等 → 指向性判定把有效证据误杀成「不指向主体」，
    最终 reliability 降级为 unsupported。归一化放在比较处，
    既修好误杀，也不破坏 metadata 的「保留图谱原名」契约。
    """
    return unicodedata.normalize("NFKC", text or "")


def _subject_names(subject: HealthEntity) -> tuple[str, ...]:
    primary = _nfkc(subject.name).strip()
    aliases = tuple(_nfkc(a) for a in subject.aliases if len(a) >= _MIN_ALIAS_LENGTH)
    return (primary, *aliases) if primary else aliases


def evidence_targets_subject(evidence: EvidenceBundle, subject: HealthEntity) -> bool:
    """判断证据集合中是否至少有一条指向 ``subject``（见模块 docstring 的判定顺序）。"""
    if not (subject.name or "").strip():
        return True
    if evidence.is_empty:
        return True

    names = _subject_names(subject)
    if not names:
        return True

    for item in evidence.items:
        content = _nfkc(item.content or "")
        entity = ""
        if item.metadata:
            entity = _nfkc(str(item.metadata.get("entity") or "")).strip()
        if entity and any(entity == name or name in entity or entity in name for name in names):
            return True
        # 图谱查询以主体为参数，返回的关系天然属于该主体；旧适配器/测试替身可能不写
        # metadata["entity"]，此时按「指向」处理，避免把图谱答案误杀成依据不足。
        if item.source_type is SourceType.KNOWLEDGE_GRAPH and not entity:
            return True
        if any(name in content for name in names):
            return True
    return False

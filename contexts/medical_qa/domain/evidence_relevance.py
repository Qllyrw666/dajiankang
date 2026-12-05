"""证据与问题的相关性判定（纯领域规则，零 IO、零外部依赖）。

**为什么要这一层**：混合检索（BM25 + 稠密向量 + RRF）总会返回 ``top_k``，
即使库里根本没有与问题相关的文档——BM25 用「药/什么/怎么」这类词也能拉到
一篇糖尿病用药文献。生成阶段把这些片段当"依据"喂给模型，模型就会写出
"现有依据讲的是…"的清单：用户看到一堆与问题无关的疾病名，却以为系统"查到了"。
（真实案例：「鼻子还会流血眼睛发涩怎么回事？应该吃什么药」召回了 5 条糖尿病/高血压文献。）

本模块只回答两件事：
1. 这批证据里**是否至少有一条真正与问题相关**；
2. **哪些条相关**（用于只展示相关依据，不展示无关片段）。

判定原则（宁可放行，不可误杀）：
- 只有**全部证据零命中**时才判 ``none``（确定无关）；
- 主体未识别、问题里也提不出任何主题词（如「你好」「谢谢」）→ ``unknown``，放行；
- 命中判据分强弱两级：主题片段/双字切片的**包含**命中为强；问题核心字命中
  ≥2 个不同字为弱（处理「鼻子流血」↔「反复鼻出血」、「失眠」↔「睡眠质量」
  这类同义改写，单字重叠是唯一可用的低成本信号）。

**禁止**把单字命中当作唯一判据：`药`/`病`/`血` 这类字在无关文献里遍地都是，
只统计单字会把"零相关"判成"相关"，那就又回到"列无关依据"的老路上。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from .enums import SourceType
from .value_objects import Evidence, EvidenceBundle, HealthEntity

__all__ = [
    "RelevanceResult",
    "judge_evidence_relevance",
    "question_anchors",
    "subject_is_placeholder",
    "VERDICT_NONE",
    "VERDICT_RELEVANT",
    "VERDICT_UNKNOWN",
]

VERDICT_RELEVANT = "relevant"
VERDICT_NONE = "none"
VERDICT_UNKNOWN = "unknown"

_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")

#: 疑问词 / 泛化动词 / 虚词：先整体删短语（按长度降序），再删单字。
#: 只删"提问框架"，不删"药/血/眼"这类主题字——它们是判定依据。
_STOP_PHRASES: tuple[str, ...] = (
    "怎么回事",
    "什么原因",
    "是什么病",
    "是什么",
    "怎么办",
    "怎么样",
    "怎么治",
    "吃什么药",
    "喝什么药",
    "用什么药",
    "吃什么",
    "喝什么",
    "用什么",
    "有什么办法",
    "有没有",
    "能不能",
    "要不要",
    "需不需要",
    "应该",
    "可以",
    "如何",
    "怎么",
    "怎样",
    "为什么",
    "哪些",
    "哪种",
    "哪个",
    "什么",
    "多少",
    "多久",
    "请问",
    "一下",
    "还有",
    "或者",
    "以及",
    "治疗",
    "办法",
    "方法",
    "建议",
    "注意",
    "忌口",
    "推荐",
    "情况",
    "回事",
)

#: 单字噪声：这些字在无关文本里高频出现，不能作为"主题字符"计数。
_GENERIC_CHARS = frozenset(
    "的了吗呢啊呀吧是的有和与跟还又该会能要吃喝用看做多个这那些什么怎样如何为什么"
    "病药治人不少好坏大小高低新旧时间问题请问一下还有或者以及情况办法方法建议注意"
)

#: 弱判据阈值：问题核心字至少要命中 2 个不同字，才算"可能相关"。
_WEAK_HIT_MIN = 2

#: 主体名里出现这些词，说明它是从问句里截出来的占位符，不是真实实体名。
_SUBJECT_NOISE_WORDS: tuple[str, ...] = (
    "什么",
    "怎么",
    "怎样",
    "如何",
    "哪些",
    "哪种",
    "多少",
    "多久",
    "应该",
    "可以",
    "回事",
    "吗",
    "呢",
    "怎么办",
)


@dataclass(frozen=True)
class RelevanceResult:
    """相关性判定结果（``verdict`` 三值：relevant / none / unknown）。"""

    verdict: str
    kept: EvidenceBundle = field(default_factory=EvidenceBundle)
    matched: int = 0
    anchors: tuple[str, ...] = ()

    @property
    def is_none(self) -> bool:
        return self.verdict == VERDICT_NONE


def _nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").strip().lower()


def _strip_stop_phrases(text: str) -> str:
    cleaned = text
    for phrase in sorted(_STOP_PHRASES, key=len, reverse=True):
        cleaned = cleaned.replace(phrase, " ")
    return cleaned


def _core_tokens(question: str) -> tuple[str, ...]:
    """问题 → 主题片段（连续中文块，长度 ≥2）。

    「鼻子还会流血眼睛发涩怎么回事？应该吃什么药」→ ``("鼻子流血眼睛发涩",)``
    """
    body = _strip_stop_phrases(_nfkc(question))
    tokens: list[str] = []
    for run in _CJK_RUN.findall(body):
        # 单字块没有判别力（如「痒」「痛」），丢弃避免误命中
        if len(run) >= 2:
            tokens.append(run)
    return tuple(tokens)


def subject_is_placeholder(subject: HealthEntity | None, question: str) -> bool:
    """主体是不是「从问句里截一段」的占位符（而非真正识别到的实体）。

    规则意图识别在没识别到实体时，会把问句片段当成主体（``disease_drugs`` 的默认）。
    此时 ``subject.name`` 就是问题本身的一大段（如「鼻子还会流血眼睛发涩什么」），
    拿它做证据指向性判定必然为 False，只能靠关键词判定。

    判据（任一成立即为占位符）：
    1. 主体名里含疑问/泛化词（「什么」「怎么」「应该」…）——真实实体名不会有；
    2. 主体名 ≥8 字，且每个字都出现在问题里（问句片段通常很长且高度重合）。
    真实实体（「低钙血症」「豆腐」「难产」）两条都不满足，不会误判。
    """
    name = _nfkc(getattr(subject, "name", "") or "")
    body = _nfkc(question)
    if not name or not body:
        return True
    if any(word in name for word in _SUBJECT_NOISE_WORDS):
        return True
    return len(name) >= 8 and set(name) <= set(body)


def question_anchors(question: str, hints: Sequence[HealthEntity] = ()) -> tuple[str, ...]:
    """收集判定锚点：已识别实体名（强）+ 主题片段（强）+ 其双字切片（强）。

    双字切片要过滤掉含泛化字的组合：``鼻子还会流血`` 会切出「还会」「会流」，
    这两个词在「酒精还会破坏肠道」里必然出现——留着它们等于把无关文献判成相关。
    """
    anchors: list[str] = []
    for hint in hints:
        name = _nfkc(hint.name)
        if len(name) >= 2:
            anchors.append(name)
    for token in _core_tokens(question):
        anchors.append(token)
        # 双字切片：处理「高血压日常」与「高血压患者」这类片段差异
        if len(token) > 2:
            for index in range(len(token) - 1):
                gram = token[index : index + 2]
                if any(char in _GENERIC_CHARS for char in gram):
                    continue
                anchors.append(gram)
    # 去重且保持稳定顺序
    return tuple(dict.fromkeys(anchors))


def _core_edges(question: str) -> frozenset[str]:
    """主题片段的**首字**：弱判据必须命中首字，才算"说的同一件事"。

    只看首字（不看尾字）是 2026-12-05 实测收紧：
    - 「头晕恶心」靠尾字「心」命中「心血管病变」→ 把糖尿病文献判成相关；
    - 「鼻子流血」靠首字「鼻」命中「反复鼻出血」→ 仍能识别同义改写。
    同义说法首字不同的场景（「拉肚子」↔「腹泻」）由实体同义词表兜，不靠字符启发式。
    """
    edges: set[str] = set()
    for token in _core_tokens(question):
        if token[0] not in _GENERIC_CHARS:
            edges.add(token[0])
    return frozenset(edges)


def _core_chars(question: str) -> frozenset[str]:
    """问题的主题字符（去掉泛化字与停用短语后的单字）。"""
    chars: set[str] = set()
    for token in _core_tokens(question):
        for char in token:
            if char not in _GENERIC_CHARS:
                chars.add(char)
    return frozenset(chars)


def _item_text(item: Evidence) -> str:
    parts = [item.content or "", item.source_name or ""]
    metadata = item.metadata or {}
    parts.append(str(metadata.get("entity") or ""))
    return _nfkc(" ".join(parts))


def _matches(
    text: str,
    anchors: tuple[str, ...],
    chars: frozenset[str],
    edges: frozenset[str],
) -> bool:
    if any(anchor in text for anchor in anchors if len(anchor) >= 2):
        return True
    # 弱判据：核心字命中 ≥2 个，且必须包含主题片段的首字或尾字。
    # 后者是关键——「原发性高血压」能靠「发」「血」凑够 2 个字，
    # 但这两个字都不是「鼻子流血眼睛发涩」的首尾字，不该算相关。
    if len(chars) < _WEAK_HIT_MIN:
        return False
    hit = {char for char in chars if char in text}
    if len(hit) < _WEAK_HIT_MIN:
        return False
    return bool(hit & edges)


def judge_evidence_relevance(
    evidence: EvidenceBundle,
    question_text: str,
    *,
    hints: Iterable[HealthEntity] = (),
) -> RelevanceResult:
    """判定证据是否与问题相关，并返回只含相关条目的子集。

    **只判文献**（``MEDICAL_DOCUMENT``）：图谱证据是"以主体为参数"的结构化查询结果，
    返回的关系天然属于该主体，用关键词再判一次只会把「豆制品推荐给哪些疾病」
    这类模板答案误杀成"没查到"。文献是整句检索，才是无关召回的来源。

    返回 ``unknown`` 时 ``kept`` 是原始集合（调用方不得裁剪）。
    """
    hints = tuple(hints)
    anchors = question_anchors(question_text, hints)
    chars = _core_chars(question_text)
    edges = _core_edges(question_text)

    humans = [item for item in evidence.items if item.source_type is SourceType.MEDICAL_DOCUMENT]
    if not humans:
        return RelevanceResult(VERDICT_UNKNOWN, kept=evidence, anchors=anchors)
    # 主题判别力不足（问题只剩单字/纯寒暄）时不下结论，避免误杀
    if not anchors or len(chars) < _WEAK_HIT_MIN:
        return RelevanceResult(VERDICT_UNKNOWN, kept=evidence, anchors=anchors)

    matched = sum(1 for item in humans if _matches(_item_text(item), anchors, chars, edges))
    if matched:
        # 有相关文献：不做裁剪。宁可多展示一条，也不要把"表述不同但相关"的文献删掉。
        return RelevanceResult(VERDICT_RELEVANT, kept=evidence, matched=matched, anchors=anchors)

    # 文献全不相关。图谱证据仍然可信（以主体为参数的结构化查询），保留并判相关。
    non_documents = EvidenceBundle(
        items=[item for item in evidence.items if item.source_type is not SourceType.MEDICAL_DOCUMENT]
    )
    if not non_documents.is_empty:
        return RelevanceResult(
            VERDICT_RELEVANT, kept=non_documents, matched=0, anchors=anchors
        )
    return RelevanceResult(VERDICT_NONE, kept=EvidenceBundle(), matched=0, anchors=anchors)

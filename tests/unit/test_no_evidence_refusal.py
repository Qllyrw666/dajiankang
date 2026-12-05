"""无依据即拒答：主体落地 + 属性逐项落地（2026-12-05 评审 §4.2）。

复现的缺陷（修复前实测）：
问「Brenneman 综合征的并发症和用药」，库里既没有该节点也没有相关文献，
检索只召回两条「儿童肥胖 / 2 型糖尿病」文献（含「并发症」字样，锚点偶然命中）。
三道既有闸门全部放过（证据"整体沾边"），`generate` 照常调 LLM，模型输出：

1. "现有资料未收录…" ← 声明无依据；
2. "**关于 Brenneman 综合征：** 通常指…" ← 用参数化知识补定义；
3. "**检索到的资料实际覆盖的是另一类问题：** 肥胖…糖尿病…" ← 转述无关召回。

关键路径：`understand` 里 `aspect` 被 18 类高置信度结果清空（`not STRONG_ASPECTS`
且 `not default_intent`），`aspect_missing` 闸门因此不生效；`query_type` 仍是
`disease_complication`，检索计划只有 kg，空结果后按 12.6 补文献，于是文献碎片
一路进 prompt，直到 `reliability` 才判 UNSUPPORTED——那时模型已经写完了。

本文件锁死修复后的不变量（I1~I6），并用第 11/12 条做「别修过头」的对照组。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from unittest.mock import MagicMock

import pytest

from contexts.medical_qa.application.graph import QAService
from contexts.medical_qa.application.state import QADependencies
from contexts.medical_qa.domain.enums import (
    AnswerStatus,
    EntityType,
    ReliabilityLevel,
    SourceType,
)
from contexts.medical_qa.domain.value_objects import Evidence, HealthEntity

pytestmark = pytest.mark.unit

_SUBJECT = "Brenneman 综合征"
_LONG_ANSWER = (
    "现有资料未收录 Brenneman 综合征的并发症和用药信息，无法据此回答这两个问题。\n\n"
    "**关于 Brenneman 综合征：** 通常指儿童上呼吸道感染后出现的肠系膜淋巴结炎。\n\n"
    "**检索到的资料实际覆盖的是另一类问题：** 儿童青少年肥胖的心血管代谢风险，"
    "以及 2 型糖尿病的药物治疗。"
)


def _doc(content: str) -> Evidence:
    """文献证据：**没有** facet / query_type 标注（真实文献就是这样）。"""
    return Evidence(
        content=content,
        source_type=SourceType.MEDICAL_DOCUMENT,
        source_name="文献.pdf",
        locator="p1#c1",
        score=0.9,
    )


def _kg(
    content: str,
    *,
    entity: str,
    facet: str = "",
    relation: str = "",
) -> Evidence:
    """图谱证据：以主体为参数的结构化事实（facet 标注是闸门的直接判据）。"""
    metadata: dict[str, object] = {"entity": entity}
    if facet:
        metadata["facet"] = facet
    if relation:
        metadata["relation"] = relation
    return Evidence(
        content=content,
        source_type=SourceType.KNOWLEDGE_GRAPH,
        source_name="知识图谱/子图",
        locator=relation or facet,
        score=1.0,
        metadata=metadata,
    )


@dataclass
class _Harness:
    hints: tuple[HealthEntity, ...] = ()
    kg_items: list[Evidence] = field(default_factory=list)
    doc_items: list[Evidence] = field(default_factory=list)
    subgraph_items: list[Evidence] | None = None
    llm_answer: str = _LONG_ANSWER
    reliability: ReliabilityLevel = ReliabilityLevel.SUPPORTED
    known_names: Iterable[str] = ()

    def __post_init__(self) -> None:
        self.kg = MagicMock()
        self.kg.query.return_value = list(self.kg_items)
        self.kg.query_subgraph.return_value = list(self.subgraph_items or [])
        self.docs = MagicMock()
        self.docs.search.return_value = list(self.doc_items)
        self.llm = MagicMock()
        self.llm.chat.return_value = self.llm_answer
        self.cache = MagicMock()
        self.cache.get.return_value = None
        self.reliability_checker = MagicMock()
        self.reliability_checker.check.return_value = self.reliability
        self.intent_fb = MagicMock()
        self.intent_fb.recognize.return_value = None
        self.hints_port = MagicMock()
        self.hints_port.resolve.side_effect = lambda _q: self.hints
        self.hints_port.known_names.return_value = tuple(self.known_names)

    def service(self) -> QAService:
        deps = {
            "kg": self.kg,
            "documents": self.docs,
            "llm": self.llm,
            "cache": self.cache,
            "reliability": self.reliability_checker,
            "intent_fallback": self.intent_fb,
            "entity_hints": self.hints_port,
            "kb_version_provider": lambda: "kbv1",
            "cache_key_prefix": "test:",
        }
        if self.subgraph_items is not None:
            deps["kg_subgraph"] = self.kg
        return QAService(QADependencies(**deps))


def _disease(name: str) -> HealthEntity:
    return HealthEntity(name, EntityType.DISEASE)


def _sentences(text: str) -> list[str]:
    return [part for part in text.replace("！", "。").replace("？", "。").split("。") if part.strip()]


# ---------------- 1. 复现：空证据 / 沾边文献都要一句话拒答 ----------------


def test_empty_evidence_refuses_with_one_sentence_and_no_llm():
    """#1 空证据：一句话拒答，且**不调 LLM**（空文本会走 no_result 固定文案）。"""
    h = _Harness(hints=(_disease(_SUBJECT),))
    answer = h.service().ask(f"{_SUBJECT}的并发症")
    assert h.llm.chat.call_count == 0
    assert answer.status is AnswerStatus.NO_RESULT
    assert len(_sentences(answer.text)) == 1
    assert len(answer.text) <= 60


def test_irrelevant_documents_do_not_reach_llm():
    """#2 缺陷原样复现：两条沾边文献（锚点「并发症」偶然命中）也不得进生成。"""
    h = _Harness(
        hints=(_disease(_SUBJECT),),
        subgraph_items=[],
        doc_items=[
            _doc("儿童青少年肥胖的心血管代谢风险与并发症管理建议包括生活方式干预。"),
            _doc("2 型糖尿病的常见并发症包括肾病、视网膜病变与周围神经病变。"),
        ],
    )
    answer = h.service().ask(f"{_SUBJECT}的并发症和用药")
    assert h.llm.chat.call_count == 0, "主体/属性都没有直接依据时不得调用 LLM"
    assert answer.status is AnswerStatus.INSUFFICIENT_EVIDENCE
    assert answer.degraded is False, "未收录不得打成服务降级（I5）"
    assert len(_sentences(answer.text)) == 1, "只允许一句话，不得有第二段"
    assert len(answer.text) <= 60
    for banned in ("通常", "肥胖", "糖尿病", "通常指", "**"):
        assert banned not in answer.text, f"不得用训练记忆补科普：命中 {banned}"
    assert _SUBJECT.replace(" ", "") in answer.text.replace(" ", ""), "拒答话术要带主体"


# ---------------- 2. 属性逐项落地（I2 / I3） ----------------


def test_only_symptom_facet_cannot_answer_drug_question():
    """#3 有主体、只有症状面 → 拒「用药」，不得只答症状。"""
    subject = "低钙血症"
    h = _Harness(
        hints=(_disease(subject),),
        kg_items=[
            _kg(
                f"{subject} 常见症状 手足抽搐",
                entity=subject,
                facet="symptoms",
                relation="has_symptom",
            )
        ],
    )
    answer = h.service().ask(f"{subject}用什么药")
    assert h.llm.chat.call_count == 0
    assert "用药" in answer.text and "未收录" in answer.text
    assert "手足抽搐" not in answer.text, "不得用症状面顶替用药面"
    assert answer.status is AnswerStatus.INSUFFICIENT_EVIDENCE


def test_documents_alone_cannot_fill_closed_aspect():
    """#8 无 facet 标注的文献不能证明「挂什么科」（闭集面向只认结构化证据）。"""
    subject = "低钙血症"
    h = _Harness(
        hints=(_disease(subject),),
        subgraph_items=[],
        doc_items=[_doc(f"{subject}患者多需长期随访，建议规律复查血钙。")],
    )
    answer = h.service().ask(f"{subject}看什么科")
    assert h.docs.search.call_count == 0, "闭集面向不跑文献"
    assert h.llm.chat.call_count == 0
    assert "就诊科室" in answer.text
    assert answer.status is AnswerStatus.INSUFFICIENT_EVIDENCE


def test_multi_aspect_partial_answer_keeps_both_parts_independent():
    """#6 一问两属性、一个有一个没有：答症状 + 单独一句拒「用药」。"""
    subject = "低钙血症"
    h = _Harness(
        hints=(_disease(subject),),
        kg_items=[
            _kg(
                f"{subject} 常见症状 手足抽搐",
                entity=subject,
                facet="symptoms",
                relation="has_symptom",
            )
        ],
        llm_answer=f"{subject}的常见症状包括手足抽搐。",
    )
    answer = h.service().ask(f"{subject}的症状和用药")
    assert h.llm.chat.call_count == 1, "有依据的属性照常生成"
    assert "手足抽搐" in answer.text, "已答的方面不得被连带删掉"
    assert "未收录" in answer.text and "用药" in answer.text
    assert answer.text.index("手足抽搐") < answer.text.index("未收录"), "两段顺序不可颠倒"
    assert answer.status is AnswerStatus.INSUFFICIENT_EVIDENCE, "部分未收录仍属依据不足"


# ---------------- 3. 主体落地（I1） ----------------


def test_near_name_entity_does_not_replace_subject():
    """#4 只有近名实体（代谢综合征）时判无依据，主体不得被替换。"""
    h = _Harness(
        subgraph_items=[
            _kg(
                "代谢综合征 常见症状 肥胖",
                entity="代谢综合征",
                facet="symptoms",
                relation="has_symptom",
            )
        ],
    )
    answer = h.service().ask("量子纠缠综合征怎么治疗")
    assert h.llm.chat.call_count == 0
    assert "代谢综合征" not in answer.text
    assert "量子纠缠综合征" in answer.text
    assert answer.status is AnswerStatus.INSUFFICIENT_EVIDENCE


def test_anchor_hit_cannot_override_missing_subject():
    """#5 主体不在库、文献锚点偶然命中（「并发症」）仍判无依据（I1 优先于锚点）。"""
    h = _Harness(
        doc_items=[
            _doc("代谢综合征的并发症包括糖耐量异常与血脂紊乱，需长期随访。"),
        ],
    )
    answer = h.service().ask("量子纠缠综合征的并发症")
    assert h.llm.chat.call_count == 0
    assert len(_sentences(answer.text)) == 1
    assert "代谢综合征" not in answer.text
    assert answer.degraded is False


def test_upper_level_concept_evidence_is_not_a_substitute():
    """#7 只有上位概念证据（自身免疫性疾病的一般治疗）不得替代具体罕见病作答。"""
    h = _Harness(
        hints=(_disease(_SUBJECT),),
        kg_items=[
            _kg(
                "自身免疫性疾病 治疗方式 糖皮质激素",
                entity="自身免疫性疾病",
                facet="treatment",
                relation="cure_way",
            )
        ],
    )
    answer = h.service().ask(f"{_SUBJECT}怎么治疗")
    assert h.llm.chat.call_count == 0
    assert "自身免疫性疾病" not in answer.text
    assert "糖皮质激素" not in answer.text


# ---------------- 4. 状态语义与追问（I4 / I5 / I6） ----------------


def test_followup_still_answers_one_sentence():
    """#9 无依据后用户追问「那还有什么」：仍只回一句，不展开。"""
    h = _Harness(hints=(_disease(_SUBJECT),))
    service = h.service()
    service.ask(f"{_SUBJECT}的并发症")
    calls_before = h.llm.chat.call_count
    answer = service.ask("那还有什么")
    assert h.llm.chat.call_count == calls_before
    assert len(_sentences(answer.text)) == 1


def test_supported_reliability_still_yields_insufficient():
    """#10 依据侧返回 SUPPORTED 也不能把「无依据」洗成 ok。"""
    h = _Harness(
        hints=(_disease(_SUBJECT),),
        subgraph_items=[],
        doc_items=[_doc("儿童肥胖的并发症包括血脂异常与糖耐量受损。")],
        reliability=ReliabilityLevel.SUPPORTED,
    )
    answer = h.service().ask(f"{_SUBJECT}的并发症和用药")
    assert h.llm.chat.call_count == 0
    assert answer.status is AnswerStatus.INSUFFICIENT_EVIDENCE
    assert answer.reliability is ReliabilityLevel.UNSUPPORTED
    assert answer.degraded is False


def test_missing_is_not_negative():
    """I6：缺失只能写成「未收录」，不得写成「资料显示该病没有…」。"""
    h = _Harness(hints=(_disease(_SUBJECT),), subgraph_items=[])
    answer = h.service().ask(f"{_SUBJECT}的并发症")
    for banned in ("没有并发症", "不会出现", "资料显示该病没有", "无并发症"):
        assert banned not in answer.text


# ---------------- 5. 对照组：新闸门不得误杀 ----------------


def test_grounded_symptom_question_still_answers():
    """#11 有依据的普通问题照常作答（防过度拒答）。"""
    subject = "感冒"
    h = _Harness(
        hints=(_disease(subject),),
        kg_items=[
            _kg(
                f"{subject} 常见症状 发热、咳嗽",
                entity=subject,
                facet="symptoms",
                relation="has_symptom",
            )
        ],
        llm_answer=f"{subject}的常见症状包括发热与咳嗽。",
    )
    answer = h.service().ask(f"{subject}的症状")
    assert h.llm.chat.call_count == 1, "有依据时必须生成，不得被新闸门误杀"
    assert answer.status is AnswerStatus.OK
    assert "发热" in answer.text
    assert "未收录" not in answer.text


def test_grounded_multi_aspect_question_is_not_truncated():
    """#12 主体在库、属性也在：正常作答且不被截断。"""
    subject = "低钙血症"
    long_answer = "低钙血症的并发症包括手足抽搐与心律失常，需定期复查血钙并遵医嘱补钙。"
    h = _Harness(
        hints=(_disease(subject),),
        kg_items=[
            _kg(
                f"{subject} 并发症 手足抽搐",
                entity=subject,
                facet="complications",
                relation="acompany_with",
            )
        ],
        llm_answer=long_answer,
    )
    answer = h.service().ask(f"{subject}的并发症")
    assert h.llm.chat.call_count == 1
    assert answer.status is AnswerStatus.OK
    assert answer.text == long_answer, "有依据的回答不得被截断或追加拒答句"

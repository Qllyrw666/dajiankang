"""S8a：路由与端到端（chain 节点真的被执行到）。

这是 v4 评审里最关键的一组用例——**"能跑但演示问句走不到新代码、测试却全绿"**。
因此这里的断言直接看 ``Answer`` 与 ``evidence``，不看内部 flag。
"""

from __future__ import annotations

from contexts.medical_qa.application.graph import QAService
from contexts.medical_qa.application.state import QADependencies
from contexts.medical_qa.domain.enums import (
    AnswerStatus,
    EntityType,
    QueryType,
    ReliabilityLevel,
    SourceType,
)
from contexts.medical_qa.domain.value_objects import Evidence, HealthEntity, Intent
from eval.fakes import FakeLlm, InMemoryCache, NullIntentFallback, StubDocumentStore

DISEASE = EntityType.DISEASE
SYMPTOM = EntityType.SYMPTOM


class _NameKg:
    def __init__(self, mapping: dict[tuple[QueryType, str], list[str]]) -> None:
        self.mapping = mapping
        self.calls: list[tuple[QueryType, str]] = []

    def query(self, intent: Intent, limit: int = 10):
        self.calls.append((intent.query_type, intent.subject.name))
        return [
            Evidence(
                content=name,
                source_type=SourceType.KNOWLEDGE_GRAPH,
                source_name="stub_kg",
                locator=intent.query_type.value,
                score=1.0,
                metadata={"entity": intent.subject.name, "query_type": intent.query_type.value},
            )
            for name in self.mapping.get((intent.query_type, intent.subject.name), [])[:limit]
        ]

    def ping(self) -> bool:
        return True


class _Hints:
    def __init__(self, entities: list[tuple[str, EntityType]]) -> None:
        self.entities = entities

    def resolve(self, question: object):
        text = str(getattr(question, "normalized", question))
        return tuple(HealthEntity(name, typ) for name, typ in self.entities if name in text)

    def known_names(self, label: str):
        return ()


class _PassReliability:
    def check(self, answer_text: str, evidence: object) -> ReliabilityLevel:
        return ReliabilityLevel.SUPPORTED


def _service(
    *,
    kg_map: dict[tuple[QueryType, str], list[str]],
    entities: list[tuple[str, EntityType]],
    chain_enabled: bool = True,
    chain_top_n: int = 2,
) -> tuple[QAService, _NameKg]:
    kg = _NameKg(kg_map)
    deps = QADependencies(
        kg=kg,
        documents=StubDocumentStore(),
        llm=FakeLlm(),
        cache=InMemoryCache(),
        reliability=_PassReliability(),
        intent_fallback=NullIntentFallback(),
        entity_hints=_Hints(entities),
        chain_enabled=chain_enabled,
        chain_top_n=chain_top_n,
        chain_hop1_limit=6,
        chain_per_mid=5,
        chain_evidence_max=12,
    )
    return QAService(deps), kg


CHAIN_MAP = {
    (QueryType.DISEASE_DRUGS, "感冒"): ["对乙酰氨基酚", "银芩胶囊"],
    (QueryType.DRUG_DISEASES, "对乙酰氨基酚"): ["感冒", "头痛", "发热"],
    (QueryType.DRUG_DISEASES, "银芩胶囊"): ["感冒", "咽痛"],
}


def test_chain_question_really_reaches_chain_node() -> None:
    """演示问句必须真的走链——这是"测试绿但演示错"的反面用例。"""
    service, kg = _service(kg_map=CHAIN_MAP, entities=[("感冒", DISEASE)])

    answer = service.ask("感冒的常用药，这些药还能治哪些病？")

    assert answer.status is AnswerStatus.OK
    assert answer.query_type is QueryType.OPEN_QUESTION  # 链命中后改判，不是 18 类
    # 第一跳 + 第二跳都被调用过（链真的执行了，而不是只查一次）
    assert (QueryType.DISEASE_DRUGS, "感冒") in kg.calls
    assert (QueryType.DRUG_DISEASES, "对乙酰氨基酚") in kg.calls
    # 证据归属仍是根实体，否则会被判 insufficient_evidence
    assert {e.metadata.get("entity") for e in answer.evidence.items} == {"感冒"}


def test_plain_single_hop_question_stays_on_18_class_path() -> None:
    """共现规则不得抢走正常单跳问法（黄金集翻转的防线）。"""
    service, kg = _service(kg_map=CHAIN_MAP, entities=[("感冒", DISEASE)])

    answer = service.ask("感冒吃什么药？")

    assert answer.query_type is QueryType.DISEASE_DRUGS
    assert kg.calls == [(QueryType.DISEASE_DRUGS, "感冒")]
    assert all("chain" not in dict(e.metadata) for e in answer.evidence.items)


def test_chain_disabled_keeps_old_behaviour() -> None:
    service, kg = _service(kg_map=CHAIN_MAP, entities=[("感冒", DISEASE)], chain_enabled=False)

    answer = service.ask("感冒的常用药，这些药还能治哪些病？")

    # 退回 18 类单跳：只查一次第一跳
    assert answer.query_type is QueryType.DISEASE_DRUGS
    assert kg.calls == [(QueryType.DISEASE_DRUGS, "感冒")]


def test_chain_partial_yields_insufficient_evidence_not_fallback() -> None:
    """闸门必须产文本：空文本会被 assemble 判成 LLM_FAILED 降级（v4 的 A1 硬伤）。"""
    service, _ = _service(
        kg_map={
            (QueryType.DISEASE_COMPLICATION, "高血压"): ["中风"],
            (QueryType.DISEASE_SYMPTOMS, "中风"): [],
        },
        entities=[("高血压", DISEASE)],
    )

    answer = service.ask("高血压的并发症分别有什么症状？")

    assert answer.status is AnswerStatus.INSUFFICIENT_EVIDENCE
    assert answer.reliability is ReliabilityLevel.UNSUPPORTED
    assert answer.degraded is False  # 不能污染成"服务降级"
    assert answer.text.strip()  # 非空
    assert "未收录" in answer.text


def test_symptom_department_chain_needs_subgraph_port() -> None:
    """链 3 未注入子图端口时必须回落原路径（科室 STRONG aspect），而不是报错。"""
    service, _kg = _service(
        kg_map={(QueryType.SYMPTOM_DISEASES, "头痛"): ["偏头痛"]},
        entities=[("头痛", SYMPTOM)],
    )

    answer = service.ask("最近总头痛，该挂什么科？")

    # 没有子图端口 → 链不成立 → 落到既有"科室面向"路径；不得 5xx、不得伪造
    assert answer.status in {
        AnswerStatus.OK,
        AnswerStatus.INSUFFICIENT_EVIDENCE,
        AnswerStatus.NO_RESULT,
    }
    assert answer.status is not AnswerStatus.SERVICE_UNAVAILABLE
    assert all(
        "chain" not in dict(e.metadata) for e in answer.evidence.items
    )

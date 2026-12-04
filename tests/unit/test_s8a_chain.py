"""S8a：组合链执行器（只调端口，不碰基础设施）。

覆盖 v4 评审的三条实现约束：
1. ``metadata["entity"]`` 必须是根实体（否则 reliability 误判为"依据不足"）；
2. 第二跳 score 递减，避免 ``bundle.top()`` 被第二跳淹没；
3. 根实体必须从第二跳剔除（"感冒的药还能治感冒"）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from contexts.medical_qa.application.chain import (
    CHAIN_SPECS,
    chain_available,
    run_chain,
)
from contexts.medical_qa.application.chain_rules import (
    CHAIN_COMPLICATION_SYMPTOMS,
    CHAIN_DRUG_TO_OTHER_DISEASES,
    CHAIN_SYMPTOM_DISEASE_DEPARTMENT,
)
from contexts.medical_qa.domain.enums import EntityType, QueryType, SourceType
from contexts.medical_qa.domain.value_objects import Evidence, HealthEntity

DISEASE = EntityType.DISEASE
SYMPTOM = EntityType.SYMPTOM
DRUG = EntityType.DRUG


class _NameKg:
    """按 (意图, 主体名) 返回裸词条，模拟 18 类模板的返回形状。"""

    def __init__(self, mapping: dict[tuple[QueryType, str], list[str]]) -> None:
        self.mapping = mapping
        self.calls: list[tuple[QueryType, str, int]] = []

    def query(self, intent, limit: int = 10):  # noqa: ANN001 - 测试替身
        self.calls.append((intent.query_type, intent.subject.name, int(limit)))
        names = self.mapping.get((intent.query_type, intent.subject.name), [])
        return [
            Evidence(
                content=name,
                source_type=SourceType.KNOWLEDGE_GRAPH,
                source_name="stub_kg",
                locator=intent.query_type.value,
                score=1.0,
                # 关键：模板证据的 entity 是**被查询实体**（第二跳就是药名）
                metadata={"entity": intent.subject.name, "query_type": intent.query_type.value},
            )
            for name in names[:limit]
        ]

    def ping(self) -> bool:
        return True


class _Subgraph:
    def __init__(self, mapping: dict[str, list[str]]) -> None:
        self.mapping = mapping
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def query_subgraph(self, *, entities, facets, hops=1, limit=40, deadline_at=0.0):  # noqa: ANN001
        entity = entities[0]
        self.calls.append((entity.name, tuple(facets)))
        return [
            Evidence(
                content=f"{entity.name} 就诊科室 {dep}",
                source_type=SourceType.KNOWLEDGE_GRAPH,
                source_name="stub_subgraph",
                locator="belongs_to",
                score=0.9,
                metadata={"entity": entity.name, "anchor": entity.name, "facet": "department"},
            )
            for dep in self.mapping.get(entity.name, [])[:limit]
        ]


def _deps(**overrides) -> SimpleNamespace:  # noqa: ANN003
    base = dict(
        kg=_NameKg({}),
        kg_subgraph=None,
        chain_hop1_limit=6,
        chain_top_n=2,
        chain_per_mid=5,
        chain_evidence_max=12,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


DRUG_MAP = {
    (QueryType.DISEASE_DRUGS, "感冒"): ["对乙酰氨基酚", "银芩胶囊", "Ⅰ"],
    (QueryType.DRUG_DISEASES, "对乙酰氨基酚"): ["感冒", "头痛", "发热"],
    (QueryType.DRUG_DISEASES, "银芩胶囊"): ["感冒", "咽痛"],
}


def test_chain1_filters_root_and_rebases_metadata() -> None:
    kg = _NameKg(DRUG_MAP)
    deps = _deps(kg=kg)

    outcome = run_chain(deps, CHAIN_DRUG_TO_OTHER_DISEASES, HealthEntity("感冒", DISEASE))

    assert outcome.empty is False
    assert outcome.partial is False
    assert outcome.mids == ("对乙酰氨基酚", "银芩胶囊")  # 单字符 "Ⅰ" 被丢弃
    contents = [e.content for e in outcome.evidence.items]
    # 根实体不得出现在第二跳结果里
    assert not any("还可用于:感冒" in c or "还可用于：感冒" in c for c in contents)
    # 注意：Evidence 构造时做 NFKC 归一化，全角「：，」会变成半角，断言只取实体名
    assert any("对乙酰氨基酚" in c and "头痛、发热" in c for c in contents)
    # metadata 必须是根实体（否则 evidence_targets_subject 判否）
    assert {e.metadata["entity"] for e in outcome.evidence.items} == {"感冒"}
    assert {e.metadata["anchor"] for e in outcome.evidence.items} == {"感冒", "对乙酰氨基酚", "银芩胶囊"}


def test_chain1_score_decays_for_second_hop() -> None:
    deps = _deps(kg=_NameKg(DRUG_MAP))
    outcome = run_chain(deps, CHAIN_DRUG_TO_OTHER_DISEASES, HealthEntity("感冒", DISEASE))
    by_hop = {int(e.metadata["hop"]): e for e in outcome.evidence.items}
    assert by_hop[1].score == 1.0
    assert by_hop[2].score == pytest.approx(0.85)


def test_chain2_partial_when_no_second_hop_targets() -> None:
    kg = _NameKg({
        (QueryType.DISEASE_COMPLICATION, "高血压"): ["中风"],
        (QueryType.DISEASE_SYMPTOMS, "中风"): [],
    })
    outcome = run_chain(_deps(kg=kg), CHAIN_COMPLICATION_SYMPTOMS, HealthEntity("高血压", DISEASE))
    assert outcome.partial is True
    assert outcome.empty is False
    # 只有概述一条，绝不把"并发症列表"当成"症状"交出去
    assert len(outcome.evidence.items) == 1
    assert "并发症" in outcome.evidence.items[0].content


def test_chain_empty_when_first_hop_empty() -> None:
    outcome = run_chain(
        _deps(kg=_NameKg({})), CHAIN_DRUG_TO_OTHER_DISEASES, HealthEntity("不存在的病", DISEASE)
    )
    assert outcome.empty is True
    assert outcome.partial is False


def test_chain_budget_truncates_evidence() -> None:
    deps = _deps(kg=_NameKg(DRUG_MAP), chain_evidence_max=2)
    outcome = run_chain(deps, CHAIN_DRUG_TO_OTHER_DISEASES, HealthEntity("感冒", DISEASE))
    assert len(outcome.evidence.items) <= 2


def test_chain3_unavailable_without_subgraph_port() -> None:
    deps = _deps()
    assert chain_available(deps, CHAIN_SYMPTOM_DISEASE_DEPARTMENT) is False
    outcome = run_chain(
        deps, CHAIN_SYMPTOM_DISEASE_DEPARTMENT, HealthEntity("头痛", SYMPTOM)
    )
    assert outcome.unavailable is True
    assert outcome.empty is True


def test_chain3_rebases_subgraph_evidence_to_root_symptom() -> None:
    subgraph = _Subgraph({"偏头痛": ["神经内科"], "上颌窦炎": ["耳鼻喉科"]})
    deps = _deps(
        kg=_NameKg({
            (QueryType.SYMPTOM_DISEASES, "头痛"): ["偏头痛", "上颌窦炎"],
        }),
        kg_subgraph=subgraph,
    )
    outcome = run_chain(deps, CHAIN_SYMPTOM_DISEASE_DEPARTMENT, HealthEntity("头痛", SYMPTOM))
    assert outcome.empty is False
    assert {e.metadata["entity"] for e in outcome.evidence.items} == {"头痛"}
    assert subgraph.calls and subgraph.calls[0][1] == ("department",)


def test_every_chain_has_a_spec() -> None:
    """CHAIN_SPECS 与检测器常量必须一一对应（防止加了链名忘了声明）。"""
    assert set(CHAIN_SPECS) == {
        CHAIN_DRUG_TO_OTHER_DISEASES,
        CHAIN_COMPLICATION_SYMPTOMS,
        CHAIN_SYMPTOM_DISEASE_DEPARTMENT,
    }

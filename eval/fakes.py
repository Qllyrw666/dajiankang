"""S7：离线评估用的确定性端口替身。

设计原则：
- **零外部依赖**：不连 Neo4j / Milvus / BGE-M3 / DeepSeek / Redis，CI 可直接跑；
- **确定性**：同一问题必得同一结果，便于把评估当回归门禁；
- **可注入故障**：每个替身都能模拟不可用 / 空结果，用于横向 smoke 验收容错条款；
- **不伪造"医学正确性"**：桩数据只是可识别的占位事实，离线评估验证的是
  「路由 / 来源选择 / 状态机 / 降级 / 安全」契约，不是内容医学正确性
  （内容正确性由 S3 真实检索与 S4 真实图谱集成测试负责）。

这些替身只在 ``eval`` 中使用，不进入生产装配，也不被 ``contexts`` 反向依赖。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from contexts.medical_qa.application.graph import QAService
from contexts.medical_qa.composition import build_service
from contexts.medical_qa.domain.entities import Answer
from contexts.medical_qa.domain.enums import QueryType, ReliabilityLevel, SourceType
from contexts.medical_qa.domain.value_objects import (
    Evidence,
    EvidenceBundle,
    Intent,
    Question,
)

__all__ = [
    "FakeLlm",
    "StubKnowledgeGraph",
    "StubDocumentStore",
    "InMemoryCache",
    "NullEntityResolver",
    "NullIntentFallback",
    "FailingReliabilityChecker",
    "OfflineStack",
    "build_offline_service",
    "public_sources",
    "OFFLINE_KG_CONTENTS",
    "OFFLINE_DOC_CONTENT",
]

# 每类固定意图一条可识别占位事实；``must_contain`` 断言用的关键词取自这里。
OFFLINE_KG_CONTENTS: dict[QueryType, str] = {
    QueryType.DISEASE_SYMPTOMS: "常见症状包括发热、乏力、局部疼痛，随病情进展可能加重。",
    QueryType.SYMPTOM_DISEASES: "该症状可能提示上呼吸道感染、支气管炎等疾病，需结合检查判断。",
    QueryType.DISEASE_CAUSE: "常见病因包括感染、免疫异常与遗传因素，具体机制存在个体差异。",
    QueryType.DISEASE_PREVENTION: "预防措施包括规律作息、均衡饮食与定期体检，减少明确诱因暴露。",
    QueryType.DISEASE_TREATMENT_PERIOD: "规范治疗周期通常为 2-4 周，实际时长取决于病情与个体反应。",
    QueryType.DISEASE_TREATMENT: "治疗方式包括药物治疗、手术治疗与支持性治疗，需由医生评估选择。",
    QueryType.DISEASE_CURE: "规范治疗后治愈率较高，但存在个体差异，不能一概而论。",
    QueryType.DISEASE_SUSCEPTIBLE: "易感人群包括老年人、儿童与慢性病患者，需加强随访。",
    QueryType.DISEASE_DESC: "该疾病是一类常见的临床综合征，需结合症状与检查明确。",
    QueryType.DISEASE_COMPLICATION: "可能并发症包括感染扩散与器官功能损害，需尽早识别。",
    QueryType.DISEASE_AVOID_FOOD: "建议避免腐竹、白扁豆等不易消化食物，减少胃肠负担。",
    QueryType.DISEASE_RECOMMENDED_FOOD: "建议适量摄入优质蛋白、新鲜蔬菜与全谷物，注意烹调方式。",
    QueryType.FOOD_DISEASES_RESTRICTED: "与该食品存在限制关系的疾病包括高脂血症、胰腺炎等。",
    QueryType.FOOD_DISEASES_RECOMMENDED: "与该食品存在推荐关系的疾病包括营养不良、术后恢复期等。",
    QueryType.DISEASE_DRUGS: "常用药物以对症支持用药为主，须遵医嘱使用，不可自行加量。",
    QueryType.DRUG_DISEASES: "该药品主要用于治疗相关感染性疾病，使用前需评估禁忌。",
    QueryType.DISEASE_EXAMS: "常用检查包括血常规、影像学检查与功能评估。",
    QueryType.EXAM_DISEASES: "该检查常用于辅助诊断呼吸系统与心血管疾病。",
    # 开放式问题：给出一条多主题依据，用于验收「多来源综合 + 多次查询」
    QueryType.OPEN_QUESTION: "综合资料提示：该问题涉及生活方式、饮食结构与就医时机等多个方面。",
}

OFFLINE_DOC_CONTENT = (
    "文献资料显示：规律作息、均衡饮食与适度运动有助于改善整体健康状态，"
    "具体方案应结合个体情况由专业人员评估。"
)

_REFERENCE_MARK = "【参考依据】"
_STOP_MARK = "请依据以上内容作答"
_NUMBERED_LINE = re.compile(r"^\s*(\d+)\.\s*(.+)$")


def public_sources(answer: Answer) -> list[str]:
    """回答的对外来源列表（复用 ``Answer.to_public_dict`` 的脱敏口径）。"""
    return list(answer.to_public_dict().get("sources") or [])


class FakeLlm:
    """确定性 LLM 替身：把提示词里的「参考依据」原样整理成回答。

    - 正文模式：只复述证据，因此依据覆盖率检查会判为 ``SUPPORTED``；
    - ``unrelated``：返回与证据无关的句子，用于验收「依据不足提示」；
    - ``fail``：抛异常，用于验收「回答生成失败 → 模板降级」。
    """

    def __init__(self, *, fail: bool = False, unrelated: bool = False) -> None:
        self.fail = bool(fail)
        self.unrelated = bool(unrelated)
        self.calls: list[tuple[str, str]] = []

    def chat(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        if self.fail:
            raise RuntimeError("offline fake llm failure")
        if self.unrelated:
            return "今天阳光很好，适合出门散步。"
        return self._echo_evidence(user)

    def ping(self) -> bool:
        return not self.fail

    @staticmethod
    def _echo_evidence(user: str) -> str:
        if _REFERENCE_MARK not in user:
            return ""
        section = user.split(_REFERENCE_MARK, 1)[1]
        items: list[str] = []
        for line in section.splitlines():
            if _STOP_MARK in line:
                break
            match = _NUMBERED_LINE.match(line)
            if match:
                items.append(match.group(2).strip())
        if not items:
            return ""
        return "资料显示：" + "；".join(items) + "。"


class StubKnowledgeGraph:
    """桩图谱：按意图返回占位依据；可模拟故障 / 空结果，并记录调用。"""

    def __init__(
        self,
        contents: dict[QueryType, str] | None = None,
        *,
        fail: bool = False,
        empty: bool = False,
    ) -> None:
        self.contents = dict(contents or OFFLINE_KG_CONTENTS)
        self.fail = bool(fail)
        self.empty = bool(empty)
        self.calls: list[QueryType] = []

    def query(self, intent: Intent, limit: int = 10) -> list[Evidence]:
        self.calls.append(intent.query_type)
        if self.fail:
            raise RuntimeError("offline stub kg unavailable")
        if self.empty:
            return []
        content = self.contents.get(intent.query_type)
        if not content:
            return []
        return [
            Evidence(
                content=content,
                source_type=SourceType.KNOWLEDGE_GRAPH,
                source_name="offline_kg",
                locator=intent.query_type.value,
                score=1.0,
            )
        ]

    def ping(self) -> bool:
        return not self.fail


class StubDocumentStore:
    """桩文献库：记录检索词，便于验收「多次查询」是否用上图谱结论。"""

    def __init__(self, *, fail: bool = False, empty: bool = False) -> None:
        self.fail = bool(fail)
        self.empty = bool(empty)
        self.queries: list[str] = []

    def search(self, question: str, top_k: int = 5) -> list[Evidence]:
        self.queries.append(question)
        if self.fail:
            raise RuntimeError("offline stub document store unavailable")
        if self.empty:
            return []
        return [
            Evidence(
                content=OFFLINE_DOC_CONTENT,
                source_type=SourceType.MEDICAL_DOCUMENT,
                source_name="offline_document.pdf",
                locator="p1#c1",
                score=0.8,
            )
        ]

    def ping(self) -> bool:
        return not self.fail


class InMemoryCache:
    """内存缓存：可模拟读写故障（12.4 缓存故障不得影响问答）。"""

    def __init__(
        self,
        *,
        fail_get: bool = False,
        fail_set: bool = False,
        fail_ping: bool = False,
    ) -> None:
        self.fail_get = bool(fail_get)
        self.fail_set = bool(fail_set)
        self.fail_ping = bool(fail_ping)
        self.store: dict[str, Answer] = {}
        self.gets: list[str] = []
        self.sets: list[str] = []

    def get(self, key: str) -> Answer | None:
        self.gets.append(key)
        if self.fail_get:
            raise RuntimeError("offline cache get failure")
        return self.store.get(key)

    def set(self, key: str, value: Answer) -> None:
        self.sets.append(key)
        if self.fail_set:
            raise RuntimeError("offline cache set failure")
        self.store[key] = value

    def ping(self) -> bool:
        if self.fail_ping:
            raise RuntimeError("offline cache ping failure")
        return True


class NullEntityResolver:
    """空实体解析：离线模式不依赖图谱名称表，保持确定性。"""

    def resolve(self, question: Question | str) -> tuple:
        return ()


class NullIntentFallback:
    """空 LLM 意图兜底：离线模式只用规则识别，避免替身影响路由结果。"""

    def recognize(self, question: Question) -> Intent | None:
        return None

    def ping(self) -> bool:
        return True


class FailingReliabilityChecker:
    """依据检查故障：验收 12.5「不得声称已确认、也不阻断问答」。"""

    def check(self, answer_text: str, evidence: EvidenceBundle) -> ReliabilityLevel:
        raise RuntimeError("offline reliability checker failure")


@dataclass
class OfflineStack:
    """离线装配的全部替身，供 smoke 断言调用次数与检索词。"""

    kg: StubKnowledgeGraph
    documents: StubDocumentStore
    llm: FakeLlm
    cache: InMemoryCache = field(default_factory=InMemoryCache)


def build_offline_service(
    *,
    kg_fail: bool = False,
    kg_empty: bool = False,
    doc_fail: bool = False,
    doc_empty: bool = False,
    llm_fail: bool = False,
    llm_unrelated: bool = False,
    cache_fail: bool = False,
    reliability_fail: bool = False,
    kb_version: str = "offline-kb-v1",
) -> tuple[QAService, OfflineStack]:
    """构建完全离线的问答服务；返回服务与替身集合。"""
    stack = OfflineStack(
        kg=StubKnowledgeGraph(fail=kg_fail, empty=kg_empty),
        documents=StubDocumentStore(fail=doc_fail, empty=doc_empty),
        llm=FakeLlm(fail=llm_fail, unrelated=llm_unrelated),
        cache=InMemoryCache(fail_get=cache_fail, fail_set=cache_fail, fail_ping=cache_fail),
    )
    overrides: dict[str, object] = {
        "kg": stack.kg,
        "documents": stack.documents,
        "llm": stack.llm,
        "cache": stack.cache,
        "intent_fallback": NullIntentFallback(),
        "entity_hints": NullEntityResolver(),
        "kb_version_provider": lambda: kb_version,
        "cache_key_prefix": "eval:answer:",
    }
    if reliability_fail:
        overrides["reliability"] = FailingReliabilityChecker()
    service = build_service(overrides=overrides)
    return service, stack

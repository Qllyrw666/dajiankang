"""核实两件事（只读）：
1) FR-025 拼进文献检索词的图谱文本，是否降低检索质量（同问题对比有无拼接）；
2) 「食品 + 描述类」问题是否已经在 kg.query 上空转。
"""

from __future__ import annotations

from common import snapshot_settings, utf8_stdout

utf8_stdout()
s = snapshot_settings()

from contexts.medical_qa.infrastructure.document_store import DocumentStore  # noqa: E402
from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter  # noqa: E402
from contexts.medical_qa.infrastructure.milvus_client import MilvusLiteStore  # noqa: E402
from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient  # noqa: E402

docs = DocumentStore(settings=s, store=MilvusLiteStore(settings=s))

q = "高血压患者日常要注意什么?请结合资料详细分析。"
appended = ("高血压 简介 高血压是以体循环动脉压增高为主要表现的临床综合征,是最常见的心血管疾病,"
            "长期高血压,还是多种心血管疾病的重要危险因素,并影响重要器官如心,脑,肾的功能,最终导致这些器官的功能衰竭,"
            "可分为原发性及继发性两大类,在大多数患者中,高")
print("--- 仅问题 ---")
for i, e in enumerate(docs.search(q, top_k=5), 1):
    print(i, e.locator, "|", " ".join(e.content.split())[:50])
print("--- 问题 + 图谱120字 ---")
for i, e in enumerate(docs.search(f"{q} {appended}", top_k=5), 1):
    print(i, e.locator, "|", " ".join(e.content.split())[:50])

# ---- 食品 + 描述类 ----
class CountingKG:
    def __init__(self, inner):
        self.inner = inner
        self.query_calls = 0
        self.subgraph_calls = 0

    def query(self, intent, limit=10):
        self.query_calls += 1
        return self.inner.query(intent, limit=limit)

    def query_subgraph(self, **kw):
        self.subgraph_calls += 1
        return self.inner.query_subgraph(**kw)

    def ping(self):
        return True


class FakeLLM:
    def chat(self, system, user):
        if "意图分类器" in (system or ""):
            return '{"query_type":"open_question","entity":"","entity_type":"unknown"}'
        return "结论：略。"

    def ping(self):
        return True


from contexts.medical_qa.application.graph import QAService  # noqa: E402
from contexts.medical_qa.composition import build_dependencies  # noqa: E402

client = Neo4jReadOnlyClient(settings=s)
kg = CountingKG(Neo4jKnowledgeGraphAdapter(client=client, settings=s))
deps = build_dependencies(s, overrides={"llm": FakeLLM(), "kg": kg, "documents": docs})
deps.kg_subgraph = kg
svc = QAService(deps)

for probe in ["芝麻是什么？", "芝麻适合什么病人吃？"]:
    kg.query_calls = kg.subgraph_calls = 0
    ans = svc.ask(probe)
    print(f"[{probe}] qt={ans.query_type.value} kg.query={kg.query_calls} "
          f"subgraph={kg.subgraph_calls} ev={len(ans.evidence)} "
          f"doc={sum(1 for e in ans.evidence.items if e.source_type.value == 'medical_document')}")

svc.close()
docs.close()
client.close()

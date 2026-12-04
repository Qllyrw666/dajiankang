"""核实 FR-025：开放式问题的文献检索词是否真的被"图谱结论"增强（只读）。

结论依据：记录 documents.search 的**入参**，与原始问题对比。
"""

from __future__ import annotations

import json

from common import neo4j_client, snapshot_settings, utf8_stdout

utf8_stdout()

s = snapshot_settings()

from contexts.medical_qa.infrastructure.document_store import DocumentStore  # noqa: E402
from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter  # noqa: E402
from contexts.medical_qa.infrastructure.milvus_client import MilvusLiteStore  # noqa: E402
from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient  # noqa: E402

client = Neo4jReadOnlyClient(settings=s)
kg = Neo4jKnowledgeGraphAdapter(client=client, settings=s)
docs = DocumentStore(settings=s, store=MilvusLiteStore(settings=s))


class RecordingDocs:
    def __init__(self, inner):
        self.inner = inner
        self.queries: list[str] = []

    def search(self, question, top_k=5):
        self.queries.append(question)
        return self.inner.search(question, top_k=top_k)

    def ping(self):
        return self.inner.ping()


rec = RecordingDocs(docs)

from contexts.medical_qa.application.graph import QAService  # noqa: E402
from contexts.medical_qa.composition import build_dependencies  # noqa: E402

from importlib import import_module

mod = import_module("05_run_pipeline") if False else None  # noqa: F841


class FakeLLM:
    def chat(self, system, user):
        if "意图分类器" in (system or ""):
            return '{"query_type":"open_question","entity":"","entity_type":"unknown"}'
        return "结论：依据已列出的资料整理。"

    def ping(self):
        return True


overrides = {"llm": FakeLLM(), "kg": kg, "documents": rec}
deps = build_dependencies(s, overrides=overrides)
deps.kg_subgraph = kg
svc = QAService(deps)

cases = [
    ("E01", "高血压患者日常要注意什么？请结合资料详细分析。"),
    ("F10", "孩子有点胖，怎么控制体重比较安全？"),
]
from contexts.medical_qa.domain.value_objects import Question  # noqa: E402

out = {}
for cid, q in cases:
    rec.queries.clear()
    ans = svc.ask(q)
    normalized = Question.of(q, max_length=200).normalized
    doc_query = rec.queries[0] if rec.queries else None
    out[cid] = {
        "question": q,
        "normalized_question": normalized,
        "query_type": ans.query_type.value if ans.query_type else None,
        "doc_search_calls": len(rec.queries),
        "doc_query": doc_query,
        "graph_terms_appended": bool(doc_query and doc_query != normalized),
        "appended_part": (doc_query[len(normalized):].strip() if doc_query and doc_query != normalized else ""),
        "evidence_count": len(ans.evidence),
    }
    print(f"[{cid}] qt={out[cid]['query_type']} ev={out[cid]['evidence_count']} "
          f"graph_terms_appended={out[cid]['graph_terms_appended']}")
    print("    doc_query:", (doc_query or "")[:180])
    print("    appended :", out[cid]["appended_part"][:120])

svc.close()
docs.close()

print("--- Food 节点属性键 ---")
for row in client.query("MATCH (n:Food) RETURN keys(n) AS k LIMIT 5"):
    print(row["k"])
print("--- 芝麻 属性 ---")
print(client.query("MATCH (n:Food {name:'芝麻'}) RETURN keys(n) AS k, n.name AS name"))
client.close()

"""第三轮评估用的只读核验：

A) 按面配额的实际代价：子图每面返回条数 vs 图谱可用条数（覆盖率）
B) 「固定意图 + 文献修饰」问法改判 open 后，药品/忌口类证据是否真的丢了
C) 有/无 LLM 兜底两轮的双源差异，究竟是缺文献还是缺图谱
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict

from common import read_json, snapshot_settings, utf8_stdout

utf8_stdout()
s = snapshot_settings()

from contexts.medical_qa.application.graph import QAService  # noqa: E402
from contexts.medical_qa.composition import build_dependencies  # noqa: E402
from contexts.medical_qa.domain.enums import EntityType  # noqa: E402
from contexts.medical_qa.domain.facets import _OPEN_FACETS  # noqa: E402
from contexts.medical_qa.domain.value_objects import HealthEntity  # noqa: E402
from contexts.medical_qa.infrastructure.document_store import DocumentStore  # noqa: E402
from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter  # noqa: E402
from contexts.medical_qa.infrastructure.milvus_client import MilvusLiteStore  # noqa: E402
from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient  # noqa: E402

client = Neo4jReadOnlyClient(settings=s)
kg = Neo4jKnowledgeGraphAdapter(client=client, settings=s)

print("=" * 78)
print("A) 按面配额代价：子图返回 vs 图谱可用")
print("=" * 78)
AVAIL = {
    "symptoms": "MATCH (d:Disease {name:$n})-[:has_symptom]->(x) RETURN count(DISTINCT x) AS c",
    "drugs": "MATCH (d:Disease {name:$n})-[:command_drug|recommand_drug]->(x) RETURN count(DISTINCT x) AS c",
    "food": "MATCH (d:Disease {name:$n})-[:do_eat|recommand_eat|no_eat]->(x) RETURN count(DISTINCT x) AS c",
    "checks": "MATCH (d:Disease {name:$n})-[:need_check]->(x) RETURN count(DISTINCT x) AS c",
    "complications": "MATCH (d:Disease {name:$n})-[:acompany_with]->(x) RETURN count(DISTINCT x) AS c",
    "department": "MATCH (d:Disease {name:$n})-[:belongs_to]->(x) RETURN count(DISTINCT x) AS c",
}
for entity in ("感冒", "高血压", "糖尿病", "肺炎"):
    out = kg.query_subgraph(
        entities=(HealthEntity(entity, EntityType.DISEASE),),
        facets=_OPEN_FACETS, hops=2, limit=40,
    )
    got = Counter(e.metadata.get("facet") for e in out)
    line = [f"{entity}: 返回{len(out)}条"]
    for facet, cypher in AVAIL.items():
        avail = int(client.query(cypher, {"n": entity})[0]["c"])
        line.append(f"{facet} {got.get(facet,0)}/{avail}")
    print(" | ".join(line))

print()
print("=" * 78)
print("B) 固定意图 + 文献修饰 被改判后，结构化证据是否丢失")
print("=" * 78)
docs = DocumentStore(settings=s, store=MilvusLiteStore(settings=s))


class FakeLLM:
    def chat(self, system, user):
        if "意图分类器" in (system or ""):
            return '{"query_type":"open_question","entity":"","entity_type":"unknown"}'
        return "结论：略。"

    def ping(self):
        return True


deps = build_dependencies(s, overrides={"llm": FakeLLM(), "kg": kg, "documents": docs})
deps.kg_subgraph = kg
svc = QAService(deps)
probes = [
    "高血压指南推荐用什么药？",
    "糖尿病治疗机制是什么？",
    "感冒有哪些症状？",
    "高血压不能吃什么？",
]
for q in probes:
    ans = svc.ask(q)
    loc = Counter(str(e.locator) for e in ans.evidence.items)
    kg_n = sum(1 for e in ans.evidence.items if e.source_type.value == "knowledge_graph")
    doc_n = sum(1 for e in ans.evidence.items if e.source_type.value == "medical_document")
    print(f"[{q}] qt={ans.query_type.value} kg={kg_n} doc={doc_n} "
          f"| loc={dict(list(loc.items())[:6])}")
svc.close()
docs.close()

print()
print("=" * 78)
print("C) 有兜底 vs 无兜底：双源差异归因")
print("=" * 78)
v2 = {r["id"]: r for r in read_json("run_results.json")["results"]}
nf = {r["id"]: r for r in read_json("run_results_nofallback.json")["results"]}
both_lost, not_doc, not_kg = [], [], []
for cid, r in v2.items():
    if len(r["sources"]) > 1 and len(nf[cid]["sources"]) <= 1:
        both_lost.append(cid)
        if "medical_document" not in nf[cid]["sources"]:
            not_doc.append(cid)
        if "knowledge_graph" not in nf[cid]["sources"]:
            not_kg.append(cid)
print("v2 双源但无兜底掉成单源:", len(both_lost), both_lost)
print("  其中 无兜底缺文献:", len(not_doc), not_doc)
print("  其中 无兜底缺图谱:", len(not_kg), not_kg)
extra = [c for c in v2 if "medical_document" in v2[c]["sources"] and "medical_document" not in nf[c]["sources"]]
print("v2 有文献、无兜底无文献:", len(extra), extra[:20])
c21 = [c for c in v2 if "medical_document" in v2[c]["sources"] and c.startswith(("A", "B", "C"))]
print("A/B/C（固定类）里出现文献的用例:", c21, [(c, v2[c]["query_type"]) for c in c21])
json.dump({"both_lost": both_lost, "not_doc": not_doc, "not_kg": not_kg, "fixed_with_doc": c21},
          open("out/probe_round3.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
client.close()

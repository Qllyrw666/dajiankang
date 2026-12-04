"""核查 A17：department 面是否真的取到了 belongs_to 证据（只读）。"""

from __future__ import annotations

from collections import Counter

from common import snapshot_settings, utf8_stdout

utf8_stdout()
s = snapshot_settings()

from contexts.medical_qa.domain.facets import facets_for_intent  # noqa: E402
from contexts.medical_qa.domain.value_objects import HealthEntity, Intent  # noqa: E402
from contexts.medical_qa.domain.enums import EntityType, QueryType  # noqa: E402
from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter  # noqa: E402
from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient  # noqa: E402

client = Neo4jReadOnlyClient(settings=s)
kg = Neo4jKnowledgeGraphAdapter(client=client, settings=s)

intent = Intent(
    query_type=QueryType.OPEN_QUESTION,
    subject=HealthEntity("感冒", EntityType.DISEASE),
    raw_question="感冒应该挂什么科室？",
)
facets = facets_for_intent(intent)
print("facets:", facets)

rows = kg.query_subgraph(
    entities=(HealthEntity("感冒", EntityType.DISEASE),),
    facets=facets,
    hops=2,
    limit=40,
)
print("total evidence:", len(rows))
print("by facet:", Counter(e.metadata.get("facet") for e in rows))
print("by relation:", Counter(e.metadata.get("relation") for e in rows))
dept = [e for e in rows if e.metadata.get("relation") == "belongs_to"]
print("belongs_to evidence:", len(dept))
for e in dept[:5]:
    print("  ", e.content, "|", e.locator, "| score", e.score)
print("--- 直接查图谱 ---")
print(client.query(
    "MATCH (d:Disease {name:$n})-[:belongs_to]->(p:Department) RETURN p.name AS v LIMIT 5",
    {"n": "感冒"},
))
client.close()

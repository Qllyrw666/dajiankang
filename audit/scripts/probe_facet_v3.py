"""0-a 验收：facet 分布 vs v1 基线（只读）。"""

from __future__ import annotations

from collections import Counter

from common import snapshot_settings, utf8_stdout, write_json

utf8_stdout()
s = snapshot_settings()

from contexts.medical_qa.domain.enums import EntityType  # noqa: E402
from contexts.medical_qa.domain.facets import _OPEN_FACETS  # noqa: E402
from contexts.medical_qa.domain.value_objects import HealthEntity  # noqa: E402
from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter  # noqa: E402
from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient  # noqa: E402

# v1 基线：撤销按面均分前、且 department 不在开放面时的实测分布
V1 = {
    "感冒": {"definition": 1, "cause": 1, "symptoms": 9, "drugs": 14, "food": 12, "treatment": 3},
    "高血压": {"definition": 1, "cause": 1, "symptoms": 9, "drugs": 14, "food": 12, "treatment": 2},
    "糖尿病": {"definition": 1, "cause": 1, "symptoms": 10, "drugs": 12, "food": 12, "treatment": 3},
}

client = Neo4jReadOnlyClient(settings=s)
kg = Neo4jKnowledgeGraphAdapter(client=client, settings=s)

rows = []
for entity, v1 in V1.items():
    out = kg.query_subgraph(
        entities=(HealthEntity(entity, EntityType.DISEASE),),
        facets=_OPEN_FACETS, hops=2, limit=40,
    )
    now = dict(Counter(e.metadata.get("facet") for e in out))
    row = {"entity": entity, "total": len(out), "now": now,
           "reserved": {k: now.get(k, 0) for k in ("department", "complications", "checks")},
           "ratio": {k: round(now.get(k, 0) / v1[k], 3) for k in v1}}
    rows.append(row)
    print(entity, "total", len(out), "| v1 对比", row["ratio"], "| 稀有面", row["reserved"])

write_json("facet_v3.json", {"v1_baseline": V1, "rows": rows})
client.close()

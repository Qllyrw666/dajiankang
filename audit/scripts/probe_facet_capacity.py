"""0-a 诊断：逐面单独召回，测每个信息面的**可用上限**（只读）。"""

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

client = Neo4jReadOnlyClient(settings=s)
kg = Neo4jKnowledgeGraphAdapter(client=client, settings=s)

rows = []
for entity in ("感冒", "高血压", "糖尿病"):
    cap = {}
    for facet in _OPEN_FACETS:
        out = kg.query_subgraph(
            entities=(HealthEntity(entity, EntityType.DISEASE),),
            facets=(facet,), hops=2, limit=40,
        )
        got = Counter(e.metadata.get("facet") for e in out)
        cap[facet] = sum(got.values())
    rows.append({"entity": entity, "capacity": cap})
    print(entity, cap)

write_json("facet_capacity.json", {"rows": rows})
client.close()

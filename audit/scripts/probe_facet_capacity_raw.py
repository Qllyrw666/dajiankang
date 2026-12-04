"""0-a 诊断：把 _FACET_MAX 放宽到 20，测各面真实候选量（只读）。"""

from __future__ import annotations

from collections import Counter

from common import snapshot_settings, utf8_stdout, write_json

utf8_stdout()
s = snapshot_settings()

from contexts.medical_qa.domain.enums import EntityType  # noqa: E402
from contexts.medical_qa.domain.facets import _OPEN_FACETS  # noqa: E402
from contexts.medical_qa.domain.value_objects import HealthEntity  # noqa: E402
import contexts.medical_qa.infrastructure.knowledge_graph as kg_mod  # noqa: E402
from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient  # noqa: E402

kg_mod._FACET_MAX = 20
kg = kg_mod.Neo4jKnowledgeGraphAdapter(settings=s)

rows = []
for entity in ("感冒", "高血压", "糖尿病"):
    cap = {}
    for facet in _OPEN_FACETS:
        out = kg.query_subgraph(
            entities=(HealthEntity(entity, EntityType.DISEASE),),
            facets=(facet,), hops=2, limit=40,
        )
        cap[facet] = sum(Counter(e.metadata.get("facet") for e in out).values())
    rows.append({"entity": entity, "capacity": cap})
    print(entity, cap)

write_json("facet_capacity_raw.json", {"facet_max": 20, "rows": rows})
kg.close()

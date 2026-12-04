"""定位 C20 依据检查判为 unsupported 的原因（只读）。"""

from __future__ import annotations

import unicodedata

from common import snapshot_settings, utf8_stdout

utf8_stdout()
s = snapshot_settings()

from contexts.medical_qa.domain.evidence_rules import evidence_targets_subject  # noqa: E402
from contexts.medical_qa.domain.services import RuleBasedIntentRecognizer  # noqa: E402
from contexts.medical_qa.domain.value_objects import EvidenceBundle, Question  # noqa: E402
from contexts.medical_qa.infrastructure.entity_resolver import GraphEntityResolver  # noqa: E402
from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter  # noqa: E402
from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient  # noqa: E402
from contexts.medical_qa.infrastructure.reliability_checker import (  # noqa: E402
    EvidenceCoverageReliabilityChecker,
)

client = Neo4jReadOnlyClient(settings=s)
kg = Neo4jKnowledgeGraphAdapter(client=client, settings=s)
resolver = GraphEntityResolver(client=client)
rec = RuleBasedIntentRecognizer()

q = Question.of("白细胞计数（WBC）对应哪些疾病？", max_length=200)
hints = resolver.resolve(q)
print("hints:", [(h.name, h.type.value) for h in hints])
intent = rec.recognize(q, hints)
print("intent:", intent.query_type.value, "| subject:", repr(intent.subject.name))
ev = kg.query(intent, limit=10)
bundle = EvidenceBundle()
for item in ev:
    bundle.add(item)
print("rows:", len(ev), "| content[0]:", ev[0].content)
print("metadata entity:", repr(ev[0].metadata.get("entity")))
print("targets_subject(原样比较):", evidence_targets_subject(bundle, intent.subject))
nfkc = lambda t: unicodedata.normalize("NFKC", t)
print("NFKC 后是否相等:", nfkc(intent.subject.name) == nfkc(str(ev[0].metadata.get("entity"))))

text = "结论：" + ev[0].content + "\n\n要点：\n" + "\n".join("- " + e.content for e in ev[1:4])
print("coverage check:", EvidenceCoverageReliabilityChecker().check(text, bundle))
client.close()

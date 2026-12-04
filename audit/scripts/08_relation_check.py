"""P0-1b 专项：20 条关系用例的**目标关系面是否真的取到**（只读，无真实 LLM）。

05 只保存前 3 条证据，看不到排在后面的关系面；这里把每条用例的**全部证据
locator** 落盘，用于判定「科室/用药/忌口/检查…」是否真命中，而不是"有图谱证据"
就算过。
"""

from __future__ import annotations

import csv
import importlib.util

from common import OUT_DIR, snapshot_settings, utf8_stdout, write_json

utf8_stdout()

# 每个关系用例期望出现的关系（locator 为图谱关系名）
EXPECTED_RELATION = {
    "A01": "has_symptom", "A02": "has_symptom",
    "A03": "acompany_with", "A04": "acompany_with",
    "A05": "command_drug", "A06": "command_drug",
    "A07": "recommand_drug", "A08": "recommand_drug",
    "A09": "do_eat", "A10": "do_eat",
    "A11": "recommand_eat", "A12": "recommand_eat",
    "A13": "no_eat", "A14": "no_eat",
    "A15": "need_check", "A16": "need_check",
    "A17": "belongs_to", "A18": "belongs_to",
    "A19": "drugs_of", "A20": "drugs_of",
}


def main() -> None:
    spec = importlib.util.spec_from_file_location(
        "run05", OUT_DIR.parent / "scripts" / "05_run_pipeline.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]

    cases = [c for c in csv.DictReader((OUT_DIR / "cases.csv").open(encoding="utf-8-sig"))
             if c["id"] in EXPECTED_RELATION]
    settings = snapshot_settings()

    from contexts.medical_qa.infrastructure.document_store import DocumentStore
    from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter
    from contexts.medical_qa.infrastructure.milvus_client import MilvusLiteStore
    from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient

    kg_client = Neo4jReadOnlyClient(settings=settings)
    kg_inner = Neo4jKnowledgeGraphAdapter(client=kg_client, settings=settings)
    docs_inner = DocumentStore(settings=settings, store=MilvusLiteStore(settings=settings))
    kg = mod.CountingKG(kg_inner)
    docs = mod.CountingDocs(docs_inner)
    svc, _deps = mod.build(settings, mod.FakeLLM(), kg, docs)
    docs_inner.search("预热", top_k=1)

    rows = []
    for case in cases:
        kg.reset()
        docs.reset()
        answer = svc.ask(case["question"])
        locators = [str(item.locator) for item in answer.evidence.items]
        relations = {
            str(item.metadata.get("relation"))
            for item in answer.evidence.items
            if item.metadata and item.metadata.get("relation")
        }
        expected = EXPECTED_RELATION[case["id"]]
        # locator 可能是复合（如 do_eat|recommand_eat）
        hit = any(expected in str(item.locator) for item in answer.evidence.items) or expected in relations
        rows.append({
            "id": case["id"],
            "question": case["question"],
            "query_type": answer.query_type.value if answer.query_type else None,
            "expected_relation": expected,
            "relation_hit": hit,
            "kg_query_rows": kg.query_rows,
            "subgraph_rows": kg.subgraph_rows,
            "evidence_count": len(answer.evidence),
            "locators": sorted(set(locators))[:20],
            "relations": sorted(relations),
            "samples": [
                f"{item.content}（{item.locator}）"
                for item in answer.evidence.items
                if expected in str(item.locator) or (item.metadata or {}).get("relation") == expected
            ][:3],
        })
    svc.close()
    docs_inner.close()
    kg_client.close()

    out = {
        "note": "P0-1b：目标关系面是否出现在证据里（不是只看 kg.query>0）",
        "total": len(rows),
        "hit": sum(1 for r in rows if r["relation_hit"]),
        "rows": rows,
    }
    write_json("a_relation_check.json", out)
    for r in rows:
        print(r["id"], r["expected_relation"], "hit" if r["relation_hit"] else "MISS",
              "| ev", r["evidence_count"], "| loc", ",".join(r["locators"][:6]))
    print("hit:", out["hit"], "/", out["total"])


if __name__ == "__main__":
    main()

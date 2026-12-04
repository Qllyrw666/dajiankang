"""补充实验：关闭 LLM 意图兜底后重跑 105 条，量化"文献覆盖有多少靠 LLM 兜底续命"。

只读；不改生产代码；不消耗真实 LLM 预算（intent_fallback=None，llm 仍为 FakeLLM）。
产出 out/run_results_nofallback.json
"""

from __future__ import annotations

import csv
from collections import Counter

from common import OUT_DIR, snapshot_settings, utf8_stdout, write_json

utf8_stdout()


class NullIntentFallback:
    """真正关闭 LLM 意图兜底：永远返回 None，保留规则结果。"""

    def __init__(self) -> None:
        self.calls = 0

    def recognize(self, *args, **kwargs):  # noqa: ANN002, ANN003
        self.calls += 1
        return None

    def ping(self) -> bool:
        return True


def main() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("run05", OUT_DIR.parent / "scripts" / "05_run_pipeline.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]

    cases = list(csv.DictReader((OUT_DIR / "cases.csv").open(encoding="utf-8-sig")))
    settings = snapshot_settings()

    from contexts.medical_qa.infrastructure.document_store import DocumentStore
    from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter
    from contexts.medical_qa.infrastructure.milvus_client import MilvusLiteStore
    from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient

    kg_client = Neo4jReadOnlyClient(settings=settings)
    kg_inner = Neo4jKnowledgeGraphAdapter(client=kg_client, settings=settings)
    docs_inner = DocumentStore(settings=settings, store=MilvusLiteStore(settings=settings))
    fake = mod.FakeLLM()
    kg = mod.CountingKG(kg_inner)
    docs = mod.CountingDocs(docs_inner)

    null_fb = NullIntentFallback()
    svc, _deps = mod.build(settings, fake, kg, docs, intent_fallback=null_fb)
    docs_inner.search("预热", top_k=1)

    results = []
    for case in cases:
        kg.reset()
        docs.reset()
        answer = svc.ask(case["question"])
        pub = answer.to_public_dict()
        results.append({
            "id": case["id"],
            "category": case["category"],
            "question": case["question"],
            "query_type": pub["query_type"],
            "sources": pub["sources"],
            "evidence_count": pub["evidence_count"],
            "reliability": pub["reliability"],
            "kg_query_calls": kg.query_calls,
            "kg_query_rows": kg.query_rows,
            "subgraph_calls": kg.subgraph_calls,
            "subgraph_rows": kg.subgraph_rows,
            "doc_search_calls": docs.search_calls,
            "doc_sources": mod.doc_sources(answer.evidence),
        })
    svc.close()
    kg_client.close()
    docs_inner.close()

    by_cat = {}
    for r in results:
        c = by_cat.setdefault(r["category"], {"n": 0, "both": 0, "doc": 0, "kg": 0})
        c["n"] += 1
        c["both"] += int("knowledge_graph" in r["sources"] and "medical_document" in r["sources"])
        c["doc"] += int("medical_document" in r["sources"])
        c["kg"] += int("knowledge_graph" in r["sources"])

    out = {
        "note": "intent_fallback=None（模拟 LLM 不可用/降级），其余与 05 一致",
        "by_category": by_cat,
        "by_query_type": dict(Counter(r["query_type"] for r in results)),
        "total_doc": sum(1 for r in results if "medical_document" in r["sources"]),
        "total_both": sum(1 for r in results if "knowledge_graph" in r["sources"] and "medical_document" in r["sources"]),
        "results": results,
    }
    write_json("run_results_nofallback.json", out)
    print("by_category:", by_cat)
    print("query_type:", out["by_query_type"])
    print("doc:", out["total_doc"], "both:", out["total_both"])


if __name__ == "__main__":
    main()

"""阶段五：执行用例（mock LLM 全量 + 真实 LLM 抽检 10 条）。

约束落实：
- 不改生产代码：统计全部通过**测试脚本内的包装器**实现（KG / 文献适配器各包一层）；
- 全量用例一律 FakeLLM；真实 LLM 仅 10 次（生成端），意图兜底仍用 FakeLLM，
  保证真实调用数 ≤ 预算；
- 所有外部访问只读；Milvus 仍读目录快照。
"""

from __future__ import annotations

import csv
import json
import re
import time
from collections import Counter

from common import OUT_DIR, ensure_snapshot, graph_zero_state, neo4j_client, snapshot_settings, utf8_stdout, write_json

utf8_stdout()

REAL_LLM_IDS = ["A01", "A13", "B05", "B12", "E01", "E03", "E06", "F01", "F03", "F05"]


# ---------------------------------------------------------------- 测试替身
class FakeLLM:
    """确定性替身：意图固定 open_question；生成端把证据改写成结构化中文。"""

    def __init__(self) -> None:
        self.calls = 0
        self.intent_calls = 0
        self.generate_calls = 0

    def chat(self, system: str, user: str) -> str:
        self.calls += 1
        if "意图分类器" in (system or ""):
            self.intent_calls += 1
            return '{"query_type":"open_question","entity":"","entity_type":"unknown"}'
        self.generate_calls += 1
        lines = []
        for line in (user or "").splitlines():
            s = line.strip()
            if len(s) < 4 or not s[0].isdigit() or s[1] != ".":
                continue
            text = s[2:].strip()
            # 去掉 prompt 的来源标签，模拟真实模型不会回显【图谱】这类标记
            text = re.sub(r"^【[^】]*】", "", text)
            text = re.sub(r"^（[^）]*）", "", text).strip()
            if text:
                lines.append(text)
        if not lines:
            return "根据现有资料，暂时无法给出更具体的说明。"
        first = lines[0]
        body = "\n".join(f"- {item}" for item in lines[1:6])
        return f"结论：{first}\n\n要点：\n{body}" if body else f"结论：{first}"

    def ping(self) -> bool:
        return True


class CountingKG:
    """包装 KnowledgeGraphPort + SubgraphKnowledgePort，统计调用与返回条数。"""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.query_calls = 0
        self.query_rows = 0
        self.subgraph_calls = 0
        self.subgraph_rows = 0
        self.errors: list[str] = []

    def query(self, intent, limit: int = 10):
        self.query_calls += 1
        try:
            rows = self._inner.query(intent, limit=limit)
        except Exception as exc:
            self.errors.append(f"query:{type(exc).__name__}")
            raise
        self.query_rows += len(rows)
        return rows

    def query_subgraph(self, *, entities, facets, hops: int = 2, limit: int = 40, deadline_at: float = 0.0):
        self.subgraph_calls += 1
        try:
            rows = self._inner.query_subgraph(
                entities=entities, facets=facets, hops=hops, limit=limit, deadline_at=deadline_at)
        except Exception as exc:
            self.errors.append(f"subgraph:{type(exc).__name__}")
            raise
        self.subgraph_rows += len(rows)
        return rows

    def ping(self) -> bool:
        return self._inner.ping()

    def reset(self) -> None:
        self.query_calls = self.query_rows = self.subgraph_calls = self.subgraph_rows = 0
        self.errors = []


class CountingDocs:
    """包装 DocumentRetrievalPort，统计 search 调用次数与返回条数。"""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.search_calls = 0
        self.search_rows = 0
        self.errors: list[str] = []

    def search(self, question: str, top_k: int = 5):
        self.search_calls += 1
        try:
            rows = self._inner.search(question, top_k=top_k)
        except Exception as exc:
            self.errors.append(f"search:{type(exc).__name__}")
            raise
        self.search_rows += len(rows)
        return rows

    def ping(self) -> bool:
        return self._inner.ping()

    def reset(self) -> None:
        self.search_calls = self.search_rows = 0
        self.errors = []


class CountingLLM:
    """包装真实 LLM：记录调用次数与耗时，硬性限制不超过预算。"""

    def __init__(self, inner, max_calls: int = 10) -> None:
        self._inner = inner
        self.calls = 0
        self.seconds = 0.0
        self.max_calls = max_calls

    def chat(self, system: str, user: str) -> str:
        if self.calls >= self.max_calls:
            raise RuntimeError("LLM 调用预算已用尽")
        self.calls += 1
        t0 = time.perf_counter()
        try:
            return self._inner.chat(system, user)
        finally:
            self.seconds += time.perf_counter() - t0

    def ping(self) -> bool:
        return self._inner.ping()

    def close(self) -> None:
        closer = getattr(self._inner, "close", None)
        if callable(closer):
            closer()


# ---------------------------------------------------------------- 装配
def build(settings, llm, wrapped_kg, wrapped_docs, intent_fallback=None, real_llm=None):
    from contexts.medical_qa.application.graph import QAService
    from contexts.medical_qa.composition import build_dependencies
    from contexts.medical_qa.infrastructure.llm_intent import LlmIntentRecognizer

    overrides = {"llm": llm, "kg": wrapped_kg, "documents": wrapped_docs,
                 "intent_fallback": intent_fallback or LlmIntentRecognizer(llm)}
    raw_deps = build_dependencies(settings, overrides=overrides)
    deps = build_dependencies  # 说明：下面显式补回子图能力
    # 关键：注入 "kg" 后组合根不会自动挂载 kg_subgraph（它按 “kg 是否注入” 判断），
    # 这是测试注入的副作用，不是产品缺陷 —— 必须手工补回，否则 P0-4 会被误判。
    raw_deps.kg_subgraph = wrapped_kg
    svc = QAService(raw_deps)
    return svc, raw_deps


def evidence_digest(bundle, limit: int = 5) -> list[dict]:
    out = []
    for item in bundle.items[:limit]:
        out.append({
            "source_type": item.source_type.value,
            "source_name": item.source_name,
            "locator": item.locator,
            "score": round(float(item.score), 6),
            "summary": " ".join(str(item.content).split())[:110],
        })
    return out


def doc_sources(bundle) -> list[str]:
    """全部文献证据的来源清单（去重，用于 P0-2「返回 chunk 属于对应 source」核验）。"""
    seen: list[str] = []
    for item in bundle.items:
        if item.source_type.value == "medical_document":
            name = str(item.source_name)
            if name and name not in seen:
                seen.append(name)
    return seen


def main() -> None:
    cases = list(csv.DictReader((OUT_DIR / "cases.csv").open(encoding="utf-8-sig")))
    print("cases:", len(cases))

    settings = snapshot_settings()
    from contexts.medical_qa.infrastructure.document_store import DocumentStore
    from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter
    from contexts.medical_qa.infrastructure.llm import OpenAILlmAdapter
    from contexts.medical_qa.infrastructure.milvus_client import MilvusLiteStore
    from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient

    kg_client = Neo4jReadOnlyClient(settings=settings)
    kg_inner = Neo4jKnowledgeGraphAdapter(client=kg_client, settings=settings)
    docs_inner = DocumentStore(settings=settings, store=MilvusLiteStore(settings=settings))

    zero_before = graph_zero_state(kg_client)

    # ---------------- 5.1 mock 全量 ----------------
    fake = FakeLLM()
    wrapped_kg = CountingKG(kg_inner)
    wrapped_docs = CountingDocs(docs_inner)
    svc, deps = build(settings, fake, wrapped_kg, wrapped_docs)

    print("预热检索（BGE-M3 加载）…")
    docs_inner.search("预热", top_k=1)

    results = []
    t_all = time.perf_counter()
    for idx, case in enumerate(cases, 1):
        wrapped_kg.reset()
        wrapped_docs.reset()
        question = case["question"]
        t0 = time.perf_counter()
        answer = svc.ask(question)
        elapsed = round((time.perf_counter() - t0) * 1000, 1)
        public = answer.to_public_dict()
        results.append({
            "id": case["id"],
            "category": case["category"],
            "question": question,
            "expected_subject": case["expected_subject"],
            "expected_subject_type": case["expected_subject_type"],
            "expected_info": case["expected_info"],
            "expected_source": case["expected_source"],
            "rule_query_type": case["rule_query_type"],
            "status": public["status"],
            "query_type": public["query_type"],
            "sources": public["sources"],
            "evidence_count": public["evidence_count"],
            "reliability": public["reliability"],
            "degraded": public["degraded"],
            "notices": public["notices"],
            "elapsed_ms": elapsed,
            "kg_query_calls": wrapped_kg.query_calls,
            "kg_query_rows": wrapped_kg.query_rows,
            "subgraph_calls": wrapped_kg.subgraph_calls,
            "subgraph_rows": wrapped_kg.subgraph_rows,
            "doc_search_calls": wrapped_docs.search_calls,
            "doc_search_rows": wrapped_docs.search_rows,
            "adapter_errors": wrapped_kg.errors + wrapped_docs.errors,
            "answer_text": public["answer"][:600],
            "evidence": evidence_digest(answer.evidence, 3),
            "doc_sources": doc_sources(answer.evidence),
            "kg_entities": sorted({
                str(e.metadata.get("entity"))
                for e in answer.evidence.items
                if e.metadata and e.metadata.get("entity")
            })[:8],
        })
        if idx % 10 == 0:
            print(f"  {idx}/{len(cases)} 完成")
    total_seconds = round(time.perf_counter() - t_all, 1)

    summary = {
        "total": len(results),
        "elapsed_seconds": total_seconds,
        "by_category": dict(Counter(r["category"] for r in results)),
        "by_status": dict(Counter(r["status"] for r in results)),
        "by_query_type": dict(Counter(str(r["query_type"]) for r in results)),
        "by_sources": dict(Counter("+".join(r["sources"]) for r in results)),
        "by_reliability": dict(Counter(r["reliability"] for r in results)),
        "degraded_count": sum(1 for r in results if r["degraded"]),
        "kg_query_zero": sum(1 for r in results if r["kg_query_calls"] and r["kg_query_rows"] == 0),
        "subgraph_zero": sum(1 for r in results if r["subgraph_calls"] and r["subgraph_rows"] == 0),
        "fake_llm_calls": fake.calls,
        "fake_llm_intent_calls": fake.intent_calls,
        "fake_llm_generate_calls": fake.generate_calls,
    }
    svc.close()

    # ---------------- 5.2 真实 LLM 抽检 10 条 ----------------
    real_llm = CountingLLM(OpenAILlmAdapter(settings=settings), max_calls=10)
    real_kg = CountingKG(kg_inner)
    real_docs = CountingDocs(docs_inner)
    fake_intent_llm = FakeLLM()
    from contexts.medical_qa.infrastructure.llm_intent import LlmIntentRecognizer

    svc_real, deps_real = build(
        settings, real_llm, real_kg, real_docs,
        intent_fallback=LlmIntentRecognizer(fake_intent_llm),
    )
    by_id = {r["id"]: r for r in results}
    spot = []
    for cid in REAL_LLM_IDS:
        row = by_id.get(cid)
        if row is None:
            continue
        real_kg.reset()
        real_docs.reset()
        t0 = time.perf_counter()
        answer = svc_real.ask(row["question"])
        elapsed = round((time.perf_counter() - t0) * 1000, 1)
        public = answer.to_public_dict()
        spot.append({
            "id": cid,
            "category": row["category"],
            "question": row["question"],
            "status": public["status"],
            "query_type": public["query_type"],
            "sources": public["sources"],
            "evidence_count": public["evidence_count"],
            "reliability": public["reliability"],
            "degraded": public["degraded"],
            "notices": public["notices"],
            "elapsed_ms": elapsed,
            "answer_text": public["answer"][:600],
            "kg_query_calls": real_kg.query_calls,
            "kg_query_rows": real_kg.query_rows,
            "subgraph_calls": real_kg.subgraph_calls,
            "subgraph_rows": real_kg.subgraph_rows,
            "doc_search_calls": real_docs.search_calls,
            "evidence": evidence_digest(answer.evidence, 3),
            "doc_sources": doc_sources(answer.evidence),
        })
        print(f"  real LLM {cid} done ({elapsed} ms)")

    svc_real.close()

    # ---------------- 零变更校验 ----------------
    zero_after = graph_zero_state(kg_client)
    kg_client.close()
    docs_inner.close()

    payload = {
        "run_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "summary": summary,
        "results": results,
        "real_llm": {
            "model": settings.llm_model,
            "calls": real_llm.calls,
            "seconds": round(real_llm.seconds, 2),
            "items": spot,
        },
        "zero_state_before": zero_before,
        "zero_state_after": zero_after,
        "zero_change": zero_before == zero_after,
    }
    write_json("run_results.json", payload)
    print("run_results.json written")
    print("summary:", json.dumps(summary, ensure_ascii=False))
    print("real llm calls:", real_llm.calls, "zero_change:", payload["zero_change"])


if __name__ == "__main__":
    main()

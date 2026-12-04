"""阶段三：向量库全量盘点（只读，Milvus Lite 快照）。

产出 out/vector_inventory.json + out/vector_inventory.md
"""

from __future__ import annotations

import json
import statistics
import time
from datetime import datetime

from common import (
    PROJECT_ROOT,
    ensure_snapshot,
    read_manifest,
    snapshot_settings,
    utf8_stdout,
    write_json,
    write_text,
)

utf8_stdout()

SELF_CHECK_QUERIES = [
    ("肾性高血压大鼠心肌肥厚 一氧化氮", "一氧化氮在肾性高血压大鼠心肌肥厚中的作用_NormalPdf.pdf"),
    ("迷走神经刺激 脑卒中后上肢运动障碍", "非侵入性迷走神经刺激治疗脑卒中后上肢运动障碍的研究进展_NormalPdf.pdf"),
    ("肠道菌群 肝癌 TACE 联合靶免治疗 预后", "肠道菌群和中晚期肝癌TACE联合靶免治疗预后相关性_NormalPdf.pdf"),
]


def summarize(text: str, limit: int = 80) -> str:
    clean = " ".join((text or "").split())
    return clean[:limit]


def main() -> None:
    started = datetime.now().isoformat(timespec="seconds")
    out: dict = {"started_at": started}

    snap = ensure_snapshot()
    settings = snapshot_settings()
    coll = settings.milvus_collection

    from pymilvus import MilvusClient

    client = MilvusClient(uri=str(snap))

    # ---------- 3.1 schema + 总行数 ----------
    describe = client.describe_collection(coll)
    stats = client.get_collection_stats(coll)
    row_count = int(stats.get("row_count", 0))
    out["collection"] = {
        "name": coll,
        "snapshot_path": str(snap),
        "row_count": row_count,
        "describe": describe,
        "stats": dict(stats),
    }

    # 全量取回文本与元数据（1230 行，一次取回）
    raw = client.query(
        collection_name=coll,
        filter="",
        output_fields=["id", "content", "source_name", "page", "chunk_id"],
        limit=row_count + 10,
    )
    rows = [dict(r) for r in (raw or [])]
    out["collection"]["fetched_rows"] = len(rows)

    # ---------- 3.2 来源清单 ----------
    by_source: dict[str, list[dict]] = {}
    for r in rows:
        by_source.setdefault(str(r.get("source_name") or ""), []).append(r)
    sources = []
    for name, items in sorted(by_source.items()):
        pages = sorted({int(i.get("page") or 0) for i in items})
        sources.append(
            {
                "source_name": name,
                "chunks": len(items),
                "page_min": min(pages) if pages else 0,
                "page_max": max(pages) if pages else 0,
                "chunk_id_min": min(int(i.get("chunk_id") or 0) for i in items),
                "chunk_id_max": max(int(i.get("chunk_id") or 0) for i in items),
            }
        )
    out["sources"] = sources
    out["source_count"] = len(sources)

    # ---------- 3.3 chunk 长度分布 ----------
    lengths = [len(str(r.get("content") or "")) for r in rows]
    lengths_sorted = sorted(lengths)
    chunk_size = int(settings.chunk_size)
    out["length_stats"] = {
        "count": len(lengths),
        "min": min(lengths) if lengths else 0,
        "max": max(lengths) if lengths else 0,
        "mean": round(statistics.fmean(lengths), 2) if lengths else 0,
        "median": statistics.median(lengths) if lengths else 0,
        "p90": lengths_sorted[int(len(lengths_sorted) * 0.9)] if lengths_sorted else 0,
        "p99": lengths_sorted[int(len(lengths_sorted) * 0.99)] if lengths_sorted else 0,
        "over_chunk_size": sum(1 for x in lengths if x > chunk_size),
        "chunk_size_config": chunk_size,
        "under_50": sum(1 for x in lengths if x < 50),
        "empty": sum(1 for x in lengths if x == 0),
        "histogram": {},
    }
    buckets = [0, 50, 100, 200, 300, 400, 500, 600, 1000, 10**9]
    hist = {}
    for i in range(len(buckets) - 1):
        lo, hi = buckets[i], buckets[i + 1]
        hist[f"[{lo},{hi})"] = sum(1 for x in lengths if lo <= x < hi)
    out["length_stats"]["histogram"] = hist

    longest = sorted(rows, key=lambda r: -len(str(r.get("content") or "")))[:5]
    out["length_stats"]["longest_samples"] = [
        {
            "id": r.get("id"),
            "source_name": r.get("source_name"),
            "page": r.get("page"),
            "length": len(str(r.get("content") or "")),
            "head": summarize(r.get("content"), 60),
        }
        for r in longest
    ]
    shortest = sorted(rows, key=lambda r: len(str(r.get("content") or "")))[:5]
    out["length_stats"]["shortest_samples"] = [
        {
            "id": r.get("id"),
            "source_name": r.get("source_name"),
            "length": len(str(r.get("content") or "")),
            "head": summarize(r.get("content"), 60),
        }
        for r in shortest
    ]

    # ---------- 3.4 每个来源抽 3 条 ----------
    samples = []
    for name, items in sorted(by_source.items()):
        pick = sorted(items, key=lambda r: (int(r.get("page") or 0), int(r.get("chunk_id") or 0)))
        step = max(1, len(pick) // 3)
        chosen = [pick[0], pick[len(pick) // 2], pick[-1]] if len(pick) >= 3 else pick
        if len(pick) > 3 and step > 1:
            chosen = [pick[0], pick[len(pick) // 2], pick[-1]]
        for r in chosen:
            samples.append(
                {
                    "source_name": name,
                    "page": int(r.get("page") or 0),
                    "chunk_id": int(r.get("chunk_id") or 0),
                    "length": len(str(r.get("content") or "")),
                    "summary": summarize(r.get("content")),
                }
            )
    out["samples"] = {"per_source": samples, "total": len(samples)}
    client.close()

    # ---------- 3.5 检索自检（真实稠密 + BM25 + RRF） ----------
    from contexts.medical_qa.infrastructure.document_store import DocumentStore, rrf_fuse, tokenize
    from contexts.medical_qa.infrastructure.milvus_client import MilvusLiteStore

    store = MilvusLiteStore(settings=settings)
    doc_store = DocumentStore(settings=settings, store=store)
    t0 = time.perf_counter()
    ping = doc_store.ping()
    out["retrieval_check"] = {"ping": ping, "ping_seconds": round(time.perf_counter() - t0, 2), "cases": []}

    # BM25 语料（与生产同一 tokenizer / 同一 MilvusPlus 参数）
    all_rows = store.fetch_all(["id", "content", "source_name", "page", "chunk_id"])
    corpus = [tokenize(str(r.get("content") or "")) for r in all_rows]
    ids = [str(r["id"]) for r in all_rows]
    id_to_row = {str(r["id"]): r for r in all_rows}
    from rank_bm25 import BM25Plus

    bm25 = BM25Plus(corpus)

    for query, expected_source in SELF_CHECK_QUERIES:
        t1 = time.perf_counter()
        evidences = doc_store.search(query, top_k=5)
        elapsed = round(time.perf_counter() - t1, 2)

        # 稠密侧单独计数（与生产同一向量化与 store.search）
        vec = doc_store.embeddings.embed_query(query)
        dense_hits = store.search(vec, 20)
        dense_ids = [str(h["id"]) for h in dense_hits]

        # BM25 侧单独计数（同 tokenizer / 同 BM25Plus，复现 DocumentStore.search 内部口径）
        scores = [float(s) for s in bm25.get_scores(tokenize(query))]
        order = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
        bm25_ids = [ids[i] for i in order[:20] if scores[i] > 0]

        # 生产 RRF 融合（同一函数）
        fused = rrf_fuse([dense_ids, bm25_ids], settings.rrf_k)
        fused_top = sorted(fused, key=lambda cid: fused[cid], reverse=True)[:3]

        out["retrieval_check"]["cases"].append(
            {
                "query": query,
                "expected_source": expected_source,
                "elapsed_seconds": elapsed,
                "dense_hits": len(dense_ids),
                "bm25_hits": len(bm25_ids),
                "dense_top1_source": (dense_hits[0].get("source_name") if dense_hits else None),
                "bm25_top1_source": (
                    id_to_row[bm25_ids[0]].get("source_name") if bm25_ids else None
                ),
                "rrf_top3": [
                    {
                        "chunk_pk": cid,
                        "rrf_score": round(float(fused[cid]), 6),
                        "source_name": id_to_row.get(cid, {}).get("source_name"),
                        "page": id_to_row.get(cid, {}).get("page"),
                        "chunk_id": id_to_row.get(cid, {}).get("chunk_id"),
                    }
                    for cid in fused_top
                ],
                "production_evidence": [
                    {
                        "rank": i + 1,
                        "source_name": e.source_name,
                        "locator": e.locator,
                        "rrf_score": round(e.score, 6),
                        "dense_rank": e.metadata.get("dense_rank"),
                        "bm25_rank": e.metadata.get("bm25_rank"),
                        "summary": summarize(e.content, 60),
                    }
                    for i, e in enumerate(evidences)
                ],
            }
        )

    doc_store.close()

    # ---------- 3.6 manifest 核对 ----------
    manifest = read_manifest()
    out["manifest_check"] = {
        "kb_version": manifest.get("kb_version"),
        "manifest_document_count": manifest.get("document_count"),
        "manifest_chunk_count": manifest.get("chunk_count"),
        "milvus_row_count": row_count,
        "milvus_source_count": len(sources),
        "rows_match": int(manifest.get("chunk_count") or -1) == row_count,
        "sources_match": int(manifest.get("document_count") or -1) == len(sources),
        "missing_in_milvus": sorted(
            {d["file"] for d in manifest.get("documents") or []} - set(by_source)
        ),
        "extra_in_milvus": sorted(set(by_source) - {d["file"] for d in manifest.get("documents") or []}),
    }
    out["finished_at"] = datetime.now().isoformat(timespec="seconds")
    write_json("vector_inventory.json", out)

    # ---------- 人读版 ----------
    L: list[str] = []
    a = L.append
    a("# 阶段三 · 向量库（Milvus Lite）全量盘点")
    a("")
    a(f"采集时间：{started}　集合：`{coll}`　快照：`{snap}`")
    a("")
    a("## 3.1 集合 schema 与总行数")
    a("")
    fields = describe.get("fields") or []
    a("| 字段 | 类型 | 说明 |")
    a("|---|---|---|")
    for f in fields:
        extra = ""
        if f.get("params"):
            extra = json.dumps(f["params"], ensure_ascii=False)
        a(f"| `{f.get('name')}` | {f.get('type')} | {extra} |")
    a("")
    a(f"总行数（`get_collection_stats().row_count`）：**{row_count}**；"
      f"实际取回 **{out['collection']['fetched_rows']}** 行（`client.query(limit=row+10)`）。")
    a("")
    a(f"索引/一致性参数：`{json.dumps({k: v for k, v in describe.items() if k not in ('fields',)}, ensure_ascii=False)[:400]}`")
    a("")
    a("## 3.2 来源清单（source_name 去重）")
    a("")
    a(f"来源数：**{len(sources)}**")
    a("")
    a("| # | 来源文件 | chunk 数 | 页码范围 | chunk_id 范围 |")
    a("|---|---|---|---|---|")
    for i, s in enumerate(sources, 1):
        a(f"| {i} | {s['source_name']} | {s['chunks']} | {s['page_min']}–{s['page_max']} | "
          f"{s['chunk_id_min']}–{s['chunk_id_max']} |")
    a("")
    a("## 3.3 chunk 长度分布")
    a("")
    ls = out["length_stats"]
    a("| 指标 | 值 |")
    a("|---|---|")
    for k in ("count", "min", "median", "mean", "p90", "p99", "max"):
        a(f"| {k} | {ls[k]} |")
    a(f"| 超过 chunk_size({chunk_size}) 的条数 | **{ls['over_chunk_size']}** |")
    a(f"| 少于 50 字 | {ls['under_50']} |")
    a(f"| 空内容 | {ls['empty']} |")
    a("")
    a("长度直方图：" + "，".join(f"{k}:{v}" for k, v in ls["histogram"].items() if v))
    a("")
    a("最长 5 条：")
    a("")
    a("| chunk | 来源 | 页 | 长度 | 摘要 |")
    a("|---|---|---|---|---|")
    for r in ls["longest_samples"]:
        a(f"| `{r['id']}` | {r['source_name']} | {r['page']} | {r['length']} | {r['head']} |")
    a("")
    a("## 3.4 抽样（每来源 3 条，共 %d 条）" % out["samples"]["total"])
    a("")
    a("| 来源 | 页 | chunk | 长度 | 内容摘要（≤80 字） |")
    a("|---|---|---|---|---|")
    for s in samples:
        a(f"| {s['source_name'][:28]}… | {s['page']} | {s['chunk_id']} | {s['length']} | {s['summary']} |")
    a("")
    a("## 3.5 检索自检（稠密 + BM25 → RRF）")
    a("")
    rc = out["retrieval_check"]
    a(f"文献适配器 ping：**{rc['ping']}**（{rc['ping_seconds']}s，含 BGE-M3 首次加载）")
    a("")
    for c in rc["cases"]:
        a(f"### 查询：`{c['query']}`（期望来源：{c['expected_source']}）")
        a("")
        a(f"- 稠密返回 **{c['dense_hits']}** 条，Top1 来源：{c['dense_top1_source']}")
        a(f"- BM25 返回 **{c['bm25_hits']}** 条，Top1 来源：{c['bm25_top1_source']}")
        a(f"- RRF 融合 Top3：")
        a("")
        a("| # | 来源 | 页 | chunk | rrf 分 |")
        a("|---|---|---|---|---|")
        for i, t in enumerate(c["rrf_top3"], 1):
            a(f"| {i} | {t['source_name']} | {t['page']} | {t['chunk_id']} | {t['rrf_score']} |")
        a("")
        a("生产 `DocumentStore.search(top_k=5)` 实际返回：")
        a("")
        a("| # | 来源 | locator | rrf | dense_rank | bm25_rank | 摘要 |")
        a("|---|---|---|---|---|---|---|")
        for e in c["production_evidence"]:
            a(f"| {e['rank']} | {e['source_name'][:24]}… | {e['locator']} | {e['rrf_score']} | "
              f"{e['dense_rank']} | {e['bm25_rank']} | {e['summary']} |")
        a("")
    a("## 3.6 与 manifest 核对")
    a("")
    mc = out["manifest_check"]
    a("| 项 | manifest | Milvus | 一致 |")
    a("|---|---|---|---|")
    a(f"| 文档/来源数 | {mc['manifest_document_count']} | {mc['milvus_source_count']} | {mc['sources_match']} |")
    a(f"| chunk 行数 | {mc['manifest_chunk_count']} | {mc['milvus_row_count']} | **{mc['rows_match']}** |")
    a("")
    a(f"kb_version：`{mc['kb_version']}`；manifest 有而库中没有：{mc['missing_in_milvus'] or '无'}；"
      f"库中有而 manifest 未列：{mc['extra_in_milvus'] or '无'}")
    write_text("vector_inventory.md", "\n".join(L) + "\n")
    print("vector_inventory.json / vector_inventory.md written")
    print("rows:", row_count, "sources:", len(sources), "samples:", len(samples))
    for c in rc["cases"]:
        print("query:", c["query"][:20], "dense:", c["dense_hits"], "bm25:", c["bm25_hits"],
              "top1:", c["rrf_top3"][0]["source_name"][:20] if c["rrf_top3"] else None)


if __name__ == "__main__":
    main()

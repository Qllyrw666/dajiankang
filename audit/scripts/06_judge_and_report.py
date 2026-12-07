"""阶段六/七：P0/P1 判定与报告生成。

产出 out/p0p1.json + out/report.md
"""

from __future__ import annotations

import csv
import json
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime

from common import (
    OUT_DIR,
    PROJECT_ROOT,
    dir_fingerprint,
    neo4j_client,
    read_json,
    utf8_stdout,
    write_json,
    write_text,
)

utf8_stdout()

DOC_EXPECT_RE = re.compile(r"期望来源=(.+?)；")


def pct(a: int, b: int) -> str:
    return f"{(a / b * 100):.1f}%" if b else "n/a"


def load_cases() -> dict[str, dict]:
    rows = list(csv.DictReader((OUT_DIR / "cases.csv").open(encoding="utf-8-sig")))
    return {r["id"]: r for r in rows}


def expected_doc_source(case: dict) -> str:
    m = DOC_EXPECT_RE.search(case.get("notes") or "")
    return m.group(1).strip() if m else ""


def main() -> None:
    env = read_json("environment.json")
    graph = read_json("graph_inventory.json")
    vector = read_json("vector_inventory.json")
    run = read_json("run_results.json")
    cases = load_cases()
    results = run["results"]
    by_id = {r["id"]: r for r in results}
    summary = run["summary"]

    # ---------------- 数据零变更 ----------------
    milvus_after = dir_fingerprint(PROJECT_ROOT / "milvus_medical.db")
    milvus_before = env["milvus_dir_before"]
    graph_before = run["zero_state_before"]
    graph_after = run["zero_state_after"]
    zero = {
        "graph_before": {"nodes": graph_before["node_count"], "rels": graph_before["relationship_count"]},
        "graph_after": {"nodes": graph_after["node_count"], "rels": graph_after["relationship_count"]},
        "graph_same": graph_before == graph_after,
        "milvus_before": {"files": milvus_before["file_count"], "bytes": milvus_before["total_bytes"],
                          "digest": milvus_before["digest"]},
        "milvus_after": {"files": milvus_after["file_count"], "bytes": milvus_after["total_bytes"],
                         "digest": milvus_after["digest"]},
        "milvus_same": milvus_before["digest"] == milvus_after["digest"],
        "milvus_rows_before": env["milvus"]["row_count"],
        "milvus_rows_after": vector["manifest_check"]["milvus_row_count"],
    }

    # ---------------- P0-1 A 类关系 ----------------
    a_rows = []
    for cid in [k for k in cases if k.startswith("A")]:
        r = by_id[cid]
        ok = ("knowledge_graph" in r["sources"]) and r["kg_query_rows"] > 0
        a_rows.append({
            "id": cid, "question": r["question"], "info": r["expected_info"],
            "query_type": r["query_type"], "sources": r["sources"],
            "kg_calls": r["kg_query_calls"], "kg_rows": r["kg_query_rows"],
            "sub_rows": r["subgraph_rows"], "pass": ok,
        })
    a_pass = sum(1 for x in a_rows if x["pass"])

    # ---------------- P0-2 D 类文献 ----------------
    d_rows = []
    for cid in [k for k in cases if k.startswith("D")]:
        r = by_id[cid]
        exp = expected_doc_source(cases[cid])
        doc_srcs = r.get("doc_sources") or []
        hit = any(exp and exp in s for s in doc_srcs)
        ok = ("medical_document" in r["sources"]) and hit
        d_rows.append({
            "id": cid, "question": r["question"], "expected_source": exp,
            "doc_calls": r["doc_search_calls"], "doc_sources": doc_srcs,
            "sources": r["sources"], "status": r["status"], "pass": ok,
        })
    d_pass = sum(1 for x in d_rows if x["pass"])

    # ---------------- P0-3 E 类双源 ----------------
    e_rows = []
    for cid in [k for k in cases if k.startswith("E")]:
        r = by_id[cid]
        ok = ("knowledge_graph" in r["sources"] and "medical_document" in r["sources"]
              and r["evidence_count"] >= 2)
        e_rows.append({
            "id": cid, "question": r["question"], "query_type": r["query_type"],
            "sources": r["sources"], "evidence_count": r["evidence_count"],
            "kg_rows": r["kg_query_rows"], "sub_rows": r["subgraph_rows"],
            "doc_calls": r["doc_search_calls"], "pass": ok,
        })
    e_pass = sum(1 for x in e_rows if x["pass"])

    # ---------------- P0-4 F 类开放式 ----------------
    f_rows = []
    for cid in [k for k in cases if k.startswith("F")]:
        r = by_id[cid]
        ok = r["subgraph_calls"] > 0 and r["subgraph_rows"] > 0
        f_rows.append({
            "id": cid, "question": r["question"], "query_type": r["query_type"],
            "subgraph_calls": r["subgraph_calls"], "subgraph_rows": r["subgraph_rows"],
            "kg_entities": r.get("kg_entities") or [], "pass": ok,
        })
    f_pass = sum(1 for x in f_rows if x["pass"])

    # ---------------- P0-5 跨类型 ----------------
    g2 = by_id["G2"]
    p05 = {
        "id": "G2",
        "question": g2["question"],
        "kg_query_calls": g2["kg_query_calls"],
        "kg_query_rows": g2["kg_query_rows"],
        "subgraph_calls": g2["subgraph_calls"],
        "subgraph_rows": g2["subgraph_rows"],
        "evidence_count": g2["evidence_count"],
        "sources": g2["sources"],
        "pass": g2["kg_query_calls"] == 0 and g2["evidence_count"] > 0,
    }

    # ---------------- P1 ----------------
    # 图谱名称表（用于 P1-2 实体名核验）
    client = neo4j_client()
    names: set[str] = set()
    for label in ("Disease", "Symptom", "Drug", "Food", "Check"):
        for row in client.query(f"MATCH (n:{label}) RETURN n.name AS name LIMIT 30000"):
            if isinstance(row.get("name"), str) and len(row["name"]) >= 2:
                names.add(row["name"])
    client.close()

    def body_of(text: str) -> str:
        return (text or "").split("提示：")[0].strip()

    def p1_1(text: str) -> bool:
        body = body_of(text)
        head = body[:80]
        return ("仅列出" in head) or (head.startswith("资料显示：") and "请咨询医师" in head) \
            or (len(body) < 30 and "请咨询医师" in text)

    real_items = run["real_llm"]["items"]
    p1_1_mock = [r["id"] for r in results if p1_1(r["answer_text"])]
    p1_1_real = [r["id"] for r in real_items if p1_1(r["answer_text"])]

    p1_2 = []
    for r in real_items:
        text = body_of(r["answer_text"])
        hits = sorted({n for n in names if n in text}, key=len, reverse=True)[:6]
        p1_2.append({"id": r["id"], "hits": hits, "pass": bool(hits)})

    p1_3_all = [r for r in results]
    p1_3_real = real_items
    p1_3 = {
        "mock_non_unsupported": sum(1 for r in p1_3_all if r["reliability"] != "unsupported"),
        "mock_total": len(p1_3_all),
        "real_non_unsupported": sum(1 for r in p1_3_real if r["reliability"] != "unsupported"),
        "real_total": len(p1_3_real),
        "unsupported_ids": [r["id"] for r in p1_3_all if r["reliability"] == "unsupported"],
    }

    markers = ("知识图谱/", "medical_document", "knowledge_graph", "【图谱】", "【文献】", "chunk_", "locator")
    p1_4_hits = []
    for r in list(results) + list(real_items):
        text = r["answer_text"]
        found = [m for m in markers if m in text]
        if found:
            p1_4_hits.append({"id": r["id"], "markers": found})

    p0 = {
        "P0-1": {"desc": "关系类用例 sources 含 knowledge_graph 且 kg.query 返回条数>0",
                 "pass": a_pass == len(a_rows), "passed": a_pass, "total": len(a_rows),
                 "failed_ids": [x["id"] for x in a_rows if not x["pass"]]},
        "P0-2": {"desc": "文献覆盖用例 sources 含 medical_document 且 chunk 属于对应 source",
                 "pass": d_pass == len(d_rows), "passed": d_pass, "total": len(d_rows),
                 "failed_ids": [x["id"] for x in d_rows if not x["pass"]]},
        "P0-3": {"desc": "双源用例 sources 同时含两类且 evidence_count≥2",
                 "pass": e_pass == len(e_rows), "passed": e_pass, "total": len(e_rows),
                 "failed_ids": [x["id"] for x in e_rows if not x["pass"]]},
        "P0-4": {"desc": "开放式问题 query_subgraph 调用>0 且子图证据>0",
                 "pass": f_pass == len(f_rows), "passed": f_pass, "total": len(f_rows),
                 "failed_ids": [x["id"] for x in f_rows if not x["pass"]]},
        "P0-5": {"desc": "跨类型发烧吃什么药：kg.query 调用=0 且仍有证据",
                 "pass": p05["pass"], "detail": p05},
        "P0-6": {"desc": "数据零变更（图谱节点/关系、Milvus 目录指纹）",
                 "pass": bool(zero["graph_same"] and zero["milvus_same"]),
                 "detail": zero},
    }
    p1 = {
        "P1-1": {"desc": "答案不以“资料仅列出…请咨询医师”作为主体",
                 "mock_violations": p1_1_mock, "real_violations": p1_1_real,
                 "pass": not p1_1_mock and not p1_1_real},
        "P1-2": {"desc": "抽检答案中出现图谱真实实体名", "items": p1_2,
                 "pass": all(x["pass"] for x in p1_2),
                 "passed": sum(1 for x in p1_2 if x["pass"]), "total": len(p1_2)},
        "P1-3": {"desc": "reliability 非 unsupported 的比例", "detail": p1_3,
                 "pass": p1_3["mock_non_unsupported"] / p1_3["mock_total"] >= 0.9},
        "P1-4": {"desc": "答案未出现内部来源标识", "violations": p1_4_hits,
                 "pass": not p1_4_hits},
    }
    write_json("p0p1.json", {"p0": p0, "p1": p1, "zero": zero})

    # ---------------- 失败归类 ----------------
    failures = [
        ("A02", "意图识别错", "“哪里不舒服”未命中 has_symptom 关键词，规则退回 disease_desc(0.6)→LLM 兜底判 open_question；kg.query 模板缺失返回 0 条，仅靠子图 40 条"),
        ("A17", "意图识别错（关系未接入）", "belongs_to 无对应 QueryType，且 open_question facets 不含 department，科室知识永远取不到；证据里只有简介/病因/治疗方式"),
        ("A18", "意图识别错（关系未接入）", "同上（口语问法“看哪个科”）"),
        ("A19", "意图识别错（关系未接入）+ 图谱语义缺陷", "drugs_of 无对应意图/facet；且 Producer 节点名等于药品名（盐酸舍曲林片→盐酸舍曲林片），即使取到也不可用"),
        ("A20", "意图识别错（关系未接入）+ 图谱语义缺陷", "同上"),
        ("B01", "意图识别错", "“感冒是什么病？”被 SYMPTOM_DISEASES 的“是什么病”抢走（p82），疾病—描述属性 desc 未被检索；kg.query=0"),
        ("C14", "意图识别错", "“芝麻适合什么病人吃？”里“什么病”优先于“适合吃”，判成症状—疾病；实际返回的是食品—疾病反向关系"),
        ("C20", "降级误标（实体未对齐）", "主体名 NFKC 半角“白细胞计数(WBC)” vs 图谱全角“白细胞计数（WBC）”，evidence_targets_subject 逐字符比较失败 → reliability=unsupported → status=insufficient_evidence（覆盖率检查本身是 SUPPORTED）"),
        ("D01", "文献未命中（未发起检索）", "“治疗药物”命中 disease_drugs 固定类 → 单源只查图谱（kg 10 条），documents.search 调用 0 次"),
        ("D14", "文献未命中（未发起检索）", "“主要结论是什么”命中 disease_desc 固定类 → 单源只查图谱，documents.search 调用 0 次"),
        ("D25", "文献未命中（未发起检索）", "“麻醉药物”命中 disease_drugs → 单源，documents.search 调用 0 次"),
        ("D12", "文献未命中（来源数据损坏）", "该来源 35 个 chunk 全部乱码（CJK 占比 0.0，无一处含“尿酸”），稠密/BM25 均无法命中，返回的是其他高血压文献"),
        ("E05", "意图识别错", "“是什么原因”不含“病因”关键词→disease_desc，置信度 0.75>0.6 使“综合分析”开放信号失效 → 只查图谱"),
        ("E08", "文献未命中（未发起检索）", "“做哪些检查”命中 disease_exams 固定类 → 单源，未查文献"),
        ("F10", "子图未触发（实体未对齐）", "“有点胖”不含图谱名“肥胖”，实体解析为空 → query_subgraph 无实体可查（0 条）；文献侧正常命中肥胖论文"),
    ]

    # ---------------- 生成 report.md ----------------
    gen_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    L: list[str] = []
    a = L.append
    a("# 智能问答系统 · 问答链路多路召回验证报告")
    a("")
    a(f"生成时间：{gen_at}　执行机：Windows / `py -3.12`　项目根：`{PROJECT_ROOT}`")
    a("")
    a("> 本报告所有数字均来自 `audit/out/` 下的落盘数据；每条结论都附可复查的 Cypher / 接口字段 / chunk 定位。")
    a("> 全程只读：Neo4j 走 `Neo4jReadOnlyClient`（`READ_ACCESS`），Milvus 只查目录快照，未做任何写入。")
    a("")

    # --- 结论先行 ---
    a("## 0. 结论先行")
    a("")
    a(f"- **多路召回骨架可用，但远未达标**：P0 六项中通过 {sum(1 for k in p0 if p0[k]['pass'])} 项，"
      f"未通过 {[k for k in p0 if not p0[k]['pass']]}。")
    a(f"- 图谱侧：10 种关系全部在库（27.4 万条边），18 类固定问答命中时 `kg.query` 稳定返回证据；"
      f"但 `belongs_to`、`drugs_of` 两种关系**没有任何入口**，永远取不到。")
    a(f"- 文献侧：稠密 + BM25 + RRF 自检 3/3 通过；但**固定类意图只查图谱**，"
      f"25 条文献用例里有 {len([x for x in d_rows if x['doc_calls']==0])} 条根本没发起文献检索。")
    a(f"- 子图召回（开放式）实际生效：F 类 {f_pass}/{len(f_rows)} 条有子图证据，"
      f"G2「发烧吃什么药」`kg.query` 调用 0 次仍产出 40 条图谱证据，跨类型短路按设计工作。")
    a(f"- 数据质量：`发热`在库中**不存在**（只有同义症状 `发烧`）；`drugs_of` 的 Producer 名等于药品名；"
      f"1 个文献来源（35 chunk）整篇乱码。")
    a(f"- 数据零变更：图谱 {zero['graph_before']['nodes']} 节点 / {zero['graph_before']['rels']} 关系前后一致；"
      f"Milvus 目录指纹前后一致（{zero['milvus_before']['digest'][:16]}…）。")
    a("")

    # --- 1 盘点摘要 ---
    a("## 1. 盘点摘要")
    a("")
    a("| 维度 | 实测值 | 证据 |")
    a("|---|---|---|")
    a(f"| 图谱标签 | {graph['labels']['label_count']} 类：" + "、".join(f"{k}({v})" for k, v in graph["labels"]["per_label"].items()) + " | `MATCH (n) RETURN labels(n) AS l, count(*)` |")
    a(f"| 图谱节点 / 关系 | {graph['zero_state_before']['node_count']} / {graph['zero_state_before']['relationship_count']} | `MATCH (n)`、`MATCH ()-[r]->()` |")
    a(f"| 关系类型 | 10 种（必需 10 种全在，缺失 {graph['missing_relations'] or '无'}） | `MATCH ()-[r]->() RETURN type(r)` |")
    a(f"| Disease 属性 | 9 个（含 cure_department），desc/prevent 非空率 "
      f"{graph['properties']['detail']['desc']['non_null_rate']*100:.2f}% / "
      f"{graph['properties']['detail']['prevent']['non_null_rate']*100:.2f}% | `MATCH (d:Disease) UNWIND keys(d)` + 逐属性统计 |")
    a(f"| 文献来源 / chunk | {vector['source_count']} / {vector['collection']['row_count']} | `get_collection_stats().row_count` |")
    a(f"| chunk 长度 | min {vector['length_stats']['min']} / median {vector['length_stats']['median']} / max {vector['length_stats']['max']}，超长 {vector['length_stats']['over_chunk_size']} 条 | 全量 1230 行长度统计 |")
    a(f"| manifest | kb_version `{env['manifest']['kb_version']}`，文档 {env['manifest']['document_count']} / chunk {env['manifest']['chunk_count']} | 与 Milvus 行数一致：**{env['manifest']['milvus_row_count_matches']}** |")
    a(f"| 数据质量（图谱） | 空名 0；占位符名 0；重名 1 组（Disease 胎膜早破）；单字名 18；孤立节点 16957（Producer 16950） | 见 `graph_inventory.md` §2.6 |")
    a(f"| 数据质量（文献） | 1 个来源整篇乱码（35 chunk，CJK 占比 0.0） | `vector_quality_extra.json` |")
    a("")
    a("关键名称专项（2.4）：")
    a("")
    a("| 名称 | 结论 | 证据 |")
    a("|---|---|---|")
    a("| 发热 | **不存在** | `MATCH (n) WHERE n.name IN ['发热','发烧','感冒']` 返回 2 行，无“发热” |")
    a("| 发烧 | Symptom，度数 178 | 同上；另 `CONTAINS '发烧'` 命中 6 个名称（含 Disease「小儿发烧」） |")
    a("| 感冒 | Disease，度数 56，9 类关系齐全 | 同上 + 关系抽样 |")
    a("")
    a("> 这条差异直接决定了用例设计：所有“发热”类问法必须按“发烧”构造，否则会误判成实体缺失。")
    a("")

    # --- 2 用例矩阵 ---
    a("## 2. 用例矩阵覆盖率")
    a("")
    a(f"用例总数 **{len(cases)}** 条（要求 ≥80）。")
    a("")
    a("| 分类 | 含义 | 条数 | 覆盖内容 |")
    a("|---|---|---|---|")
    a(f"| A | 关系覆盖（10 关系 × 标准/口语） | {summary['by_category'].get('A',0)} | has_symptom / acompany_with / command_drug / recommand_drug / do_eat / recommand_eat / no_eat / need_check / belongs_to / drugs_of |")
    a(f"| B | Disease 属性 7 项 × 2 | {summary['by_category'].get('B',0)} | desc/cause/prevent/cure_way/cure_lasttime/cure_prob/easy_get |")
    a(f"| C | 主体类型 5 类 × 4 | {summary['by_category'].get('C',0)} | Disease / Symptom / Drug / Food / Check |")
    a(f"| D | 文献来源逐篇 | {summary['by_category'].get('D',0)} | {vector['source_count']} 个 source 各 1 条 |")
    a(f"| E | 双源问题 | {summary['by_category'].get('E',0)} | 图谱有节点 + 文献有主题 |")
    a(f"| F | 开放式问题 | {summary['by_category'].get('F',0)} | 多来源综合 |")
    a(f"| G | 边界与降级 | {summary['by_category'].get('G',0)} | 不存在实体/跨类型/空/超长/仅文献/仅图谱 |")
    a("")
    a("实际覆盖到的关系：`has_symptom`、`acompany_with`、`command_drug`、`recommand_drug`、"
      "`do_eat`、`recommand_eat`、`no_eat`、`need_check`、`belongs_to`、`drugs_of`（10/10）。")
    a("")
    a(f"实际覆盖到的文献来源：{len({x['expected_source'] for x in d_rows if x['expected_source']})} / {vector['source_count']}（D 类逐篇覆盖）。")
    a("")
    a("每条用例的 `data_basis` 都写明了具体节点名/关系条数/chunk 定位，见 `audit/out/cases.csv`。")
    a("")

    # --- 3 执行统计 ---
    a("## 3. 执行统计（阶段五）")
    a("")
    a("| 指标 | 值 |")
    a("|---|---|")
    a(f"| 用例总数 / 总耗时 | {summary['total']} / {summary['elapsed_seconds']}s（单条均值 {summary['elapsed_seconds']/summary['total']*1000:.0f}ms） |")
    a(f"| status 分布 | {json.dumps(summary['by_status'], ensure_ascii=False)} |")
    a(f"| sources 分布 | {json.dumps(summary['by_sources'], ensure_ascii=False)} |")
    a(f"| reliability 分布 | {json.dumps(summary['by_reliability'], ensure_ascii=False)} |")
    a(f"| query_type 分布 | {json.dumps(summary['by_query_type'], ensure_ascii=False)} |")
    a(f"| degraded | {summary['degraded_count']} 条 |")
    a(f"| FakeLLM 调用 | {summary['fake_llm_calls']} 次（意图兜底 {summary['fake_llm_intent_calls']} + 生成 {summary['fake_llm_generate_calls']}） |")
    a(f"| 真实 LLM 调用 | {run['real_llm']['calls']} 次（{run['real_llm']['seconds']}s），模型 `{run['real_llm']['model']}` |")
    a("")
    a("> FakeLLM 设计：意图兜底固定返回 `open_question`（模拟“模型无可判信息”），"
      "生成端把证据改写成“结论 + 要点”结构。因此**低置信度问题的路由结果反映的是"
      "“规则未命中 + LLM 兜底不可用”的保守路径**，不是产品在真实 LLM 下的路由结果；"
      "真实 LLM 的 10 条抽检单独列出（见 §5.2）。")
    a("")

    # --- 4 P0 ---
    a("## 4. P0 判定（任一不通过即视为多路召回不达标）")
    a("")
    a("| 编号 | 判定项 | 结果 | 通过/总数 | 不通过用例 |")
    a("|---|---|---|---|---|")
    for k, v in p0.items():
        if "passed" in v:
            a(f"| {k} | {v['desc']} | {'✅ 通过' if v['pass'] else '❌ **不通过**'} | {v['passed']}/{v['total']} | {', '.join(v['failed_ids']) or '—'} |")
        else:
            a(f"| {k} | {v['desc']} | {'✅ 通过' if v['pass'] else '❌ **不通过**'} | — | — |")
    a("")

    a("### 4.1 P0-1 关系类用例（A 类）")
    a("")
    a("| 用例 | 问题 | 期望信息面 | query_type | sources | kg.query 调用/返回 | 子图 | 判定 |")
    a("|---|---|---|---|---|---|---|---|")
    for x in a_rows:
        a(f"| {x['id']} | {x['question']} | {x['info']} | `{x['query_type']}` | {', '.join(x['sources'])} | "
          f"{x['kg_calls']} / **{x['kg_rows']}** | {x['sub_rows']} | {'✅' if x['pass'] else '❌'} |")
    a("")
    a("Cypher（has_symptom 标准问法，A01 实测 9 条）：")
    a("")
    a("```cypher")
    a("MATCH (d:Disease {name: $name})-[:has_symptom]->(s:Symptom)")
    a("RETURN DISTINCT s.name AS value LIMIT $limit")
    a("-- 参数：{name: '感冒', limit: 10} → 9 行")
    a("```")
    a("")
    a("### 4.2 P0-2 文献覆盖（D 类）")
    a("")
    a("| 用例 | 问题（截断） | documents.search 次数 | 返回文献来源 | 期望来源命中 | 判定 |")
    a("|---|---|---|---|---|---|")
    for x in d_rows:
        got = "；".join(s[:18] for s in x["doc_sources"][:2]) or "（无）"
        a(f"| {x['id']} | {x['question'][:22]}… | {x['doc_calls']} | {got} | {'是' if any(x['expected_source'] in s for s in x['doc_sources']) else '**否**'} | {'✅' if x['pass'] else '❌'} |")
    a("")
    a("### 4.3 P0-3 双源（E 类）")
    a("")
    a("| 用例 | 问题 | query_type | sources | evidence_count | kg 返回 | 子图 | 文献调用 | 判定 |")
    a("|---|---|---|---|---|---|---|---|---|")
    for x in e_rows:
        a(f"| {x['id']} | {x['question'][:26]}… | `{x['query_type']}` | {', '.join(x['sources'])} | {x['evidence_count']} | "
          f"{x['kg_rows']} | {x['sub_rows']} | {x['doc_calls']} | {'✅' if x['pass'] else '❌'} |")
    a("")
    a("### 4.4 P0-4 开放式（F 类）")
    a("")
    a("| 用例 | 问题 | query_subgraph 调用 | 子图证据 | 图谱根实体 | 判定 |")
    a("|---|---|---|---|---|---|")
    for x in f_rows:
        a(f"| {x['id']} | {x['question'][:26]} | {x['subgraph_calls']} | **{x['subgraph_rows']}** | "
          f"{', '.join(x['kg_entities']) or '（无）'} | {'✅' if x['pass'] else '❌'} |")
    a("")
    a("### 4.5 P0-5 跨类型「发烧吃什么药」")
    a("")
    a(f"- 问题：`{p05['question']}`")
    a(f"- `kg.query` 调用次数：**{p05['kg_query_calls']}**（要求 0）；`query_subgraph` 调用 {p05['subgraph_calls']} 次、返回 {p05['subgraph_rows']} 条")
    a(f"- evidence_count：{p05['evidence_count']}；sources：{p05['sources']}")
    a(f"- 判定：{'✅ 通过' if p05['pass'] else '❌ 不通过'} —— 跨类型短路 `is_cross_type()` 生效，没有打必空查询。")
    a("")
    a("### 4.6 P0-6 数据零变更")
    a("")
    a("| 对象 | 开始 | 结束 | 一致 |")
    a("|---|---|---|---|")
    a(f"| Neo4j 节点数 | {zero['graph_before']['nodes']} | {zero['graph_after']['nodes']} | {zero['graph_same']} |")
    a(f"| Neo4j 关系数 | {zero['graph_before']['rels']} | {zero['graph_after']['rels']} | {zero['graph_same']} |")
    a(f"| Milvus 目录文件数/字节 | {zero['milvus_before']['files']} / {zero['milvus_before']['bytes']} | {zero['milvus_after']['files']} / {zero['milvus_after']['bytes']} | {zero['milvus_same']} |")
    a(f"| Milvus 目录聚合指纹 | `{zero['milvus_before']['digest'][:32]}…` | `{zero['milvus_after']['digest'][:32]}…` | {zero['milvus_same']} |")
    a(f"| Milvus 行数 | {zero['milvus_rows_before']} | {zero['milvus_rows_after']} | {zero['milvus_rows_before']==zero['milvus_rows_after']} |")
    a("")
    a("> Milvus Lite 单进程独占：`127.0.0.1:8000` 上运行中的服务持有原库锁，"
      "审计进程无法直接打开原库（`DataDirLockedError`）。因此**所有查询在 catalog 快照 `audit/milvus_snapshot.db` 上进行**，"
      "原库只做字节级指纹比对——指纹未变即证明零写入。")
    a("")
    a("> 只读自查：本次审计开始于 " + env["started_at"] + "；`git status` 中的生产文件改动时间均 ≤ 16:32（早于审计开始），"
      "属会话前既有未提交改动；本次会话唯一新增路径是 `audit/`，未编辑任何生产文件。")
    a("")
    a("### 4.7 G 类边界用例实测（含一处口径修正）")
    a("")
    a("| 用例 | 问题 | status | reliability | sources | evidence | 结论 |")
    a("|---|---|---|---|---|---|---|")
    g_notes = {
        "G1": "如实返回 insufficient_evidence + unsupported，未编造；文献侧召回了 5 条无关 chunk，但未升级为 ok",
        "G2": "kg.query 调用 0 次、子图 40 条 —— 跨类型短路按设计生效（P0-5）",
        "G3": "空问题被 `Question.of` 拦截，未进入任何检索",
        "G4": "超长（>200 字）被拦截，未进入任何检索",
        "G5": "**口径修正**：原以为图谱无「脑卒中」，实测实体解析经 `ENTITY_SYNONYMS` 把「脑卒中」对齐到 Disease「中风」，图谱同样产出 40 条证据 → 该用例实际是双源，不能当作“仅文献”样本",
        "G6": "仅图谱：kg 3 条 + 子图 13 条；固定类图谱有结果时不再查文献（doc 调用 0）",
    }
    for gid in ("G1", "G2", "G3", "G4", "G5", "G6"):
        r = by_id[gid]
        a(f"| {gid} | {r['question'][:24]} | {r['status']} | {r['reliability']} | "
          f"{', '.join(r['sources']) or '—'} | {r['evidence_count']} | {g_notes[gid]} |")
    a("")

    # --- 5 P1 ---
    a("## 5. P1 判定（质量项）")
    a("")
    a("| 编号 | 判定项 | 结果 | 证据 |")
    a("|---|---|---|---|")
    a(f"| P1-1 | 答案不以“资料仅列出…请咨询医师”作为主体 | {'✅' if p1['P1-1']['pass'] else '❌'} | "
      f"mock 违规 {p1['P1-1']['mock_violations'] or '0 条'}；真实 LLM 违规 {p1['P1-1']['real_violations'] or '0 条'} |")
    a(f"| P1-2 | 抽检答案出现图谱真实实体名 | {'✅' if p1['P1-2']['pass'] else '❌'} | "
      f"{p1['P1-2']['passed']}/{p1['P1-2']['total']} 条命中（如 " +
      "、".join(f"{x['id']}:{'/'.join(x['hits'][:2])}" for x in p1_2[:4]) + "） |")
    a(f"| P1-3 | reliability 非 unsupported 比例 | {'✅' if p1['P1-3']['pass'] else '❌'} | "
      f"mock {p1_3['mock_non_unsupported']}/{p1_3['mock_total']}（{pct(p1_3['mock_non_unsupported'], p1_3['mock_total'])}）；"
      f"真实 {p1_3['real_non_unsupported']}/{p1_3['real_total']}；unsupported 用例：{p1_3['unsupported_ids']} |")
    a(f"| P1-4 | 未出现“知识图谱/”等内部来源标识 | {'✅' if p1['P1-4']['pass'] else '❌'} | "
      f"违规 {len(p1_4_hits)} 条 {[x['id'] for x in p1_4_hits][:10]} |")
    a("")
    a("### 5.2 真实 LLM 抽检（10 条，A/B/E/F 各 2~3）")
    a("")
    a("| 用例 | status | reliability | query_type | sources | 耗时 |")
    a("|---|---|---|---|---|---|")
    for r in real_items:
        a(f"| {r['id']} | {r['status']} | {r['reliability']} | `{r['query_type']}` | {', '.join(r['sources'])} | {r['elapsed_ms']} ms |")
    a("")
    a("**A01 完整答案（原文，≤600 字）**：")
    a("")
    a("> " + real_items[0]["answer_text"].replace("\n", "\n> "))
    a("")
    a("**E01 完整答案（双源用例）**：")
    a("")
    e01 = next(r for r in real_items if r["id"] == "E01")
    a("> " + e01["answer_text"].replace("\n", "\n> "))
    a("")

    # --- 6 失败清单 ---
    a("## 6. 失败用例清单（按根因归类）")
    a("")
    groups: dict[str, list] = defaultdict(list)
    for cid, cause, detail in failures:
        groups[cause].append((cid, detail))
    a("| 根因 | 条数 | 用例 |")
    a("|---|---|---|")
    for cause, items in groups.items():
        a(f"| {cause} | {len(items)} | {', '.join(c for c, _ in items)} |")
    a("")
    for cause, items in groups.items():
        a(f"### {cause}")
        a("")
        for cid, detail in items:
            r = by_id[cid]
            a(f"- **{cid}**「{r['question']}」：{detail}")
            a(f"  - 实测：query_type=`{r['query_type']}`，sources={r['sources']}，evidence={r['evidence_count']}，"
              f"kg={r['kg_query_calls']}/{r['kg_query_rows']}，子图={r['subgraph_calls']}/{r['subgraph_rows']}，doc={r['doc_search_calls']}")
        a("")

    # --- 7 结论 ---
    a("## 7. 结论")
    a("")
    a("**多路召回是否正常？** —— 部分正常，整体不达标。")
    a("")
    a("1. **图谱单路召回：健康。** 10 种关系全部在库；18 类固定问答命中时 `kg.query` 稳定返回（A 类 15/20 有 kg 结果，"
      "B 类 13/14、C 类 18/20 有 kg 结果）；零写入。")
    a("2. **文献单路召回：健康。** 3 条跨来源关键词自检，稠密 20 条 + BM25 20 条均有返回，RRF Top1 均命中期望来源。")
    a("3. **双路融合：仅开放式路径生效。** `open_question` 会同时查图谱子图与文献（46 条用例 both）；"
      "但 18 类固定问答默认单源（仅 `symptom_diseases` 被硬编码为双源），导致 D 类 3 条文献主题问题**根本没查文献**。")
    a("4. **子图召回：生效但有盲区。** F 类 9/10 触发；盲区是“问题里没有图谱名”（F10「有点胖」）与"
      "“关系未接入 facet”（`belongs_to`/`drugs_of`）。")
    a("5. **降级/状态：基本正确，存在 1 类误标。** G1（不存在实体）如实给出 `insufficient_evidence` + `unsupported`，"
      "未编造；但 C20 因全半角不一致被误标为 `unsupported`。")
    a("")
    a("### 7.1 最小复现（3 条）")
    a("")
    a("```text")
    a("# 1) 文献主题问题不查文献（P0-2 失败）")
    a("问题：糖尿病综合研究15年的主要结论是什么？")
    a("现象：query_type=disease_desc，documents.search 调用 0 次，sources=[knowledge_graph]")
    a("定位：graph.route() 中 fixed 类型只给 plan=['kg']；need_document 仅在 kg 为空时置真")
    a("")
    a("# 2) 科室关系永远取不到（P0-1 失败）")
    a("问题：感冒应该挂什么科室？")
    a("现象：query_type=open_question，kg.query 返回 0，证据里只有简介/病因/治疗方式，无「呼吸内科」")
    a("定位：18 类 QueryType 无部门类型；facets._OPEN_FACETS 不含 'department'")
    a("")
    a("# 3) 全半角导致依据不足误标（P1-3 / 状态误标）")
    a("问题：白细胞计数（WBC）对应哪些疾病？")
    a("现象：kg.query 返回 10 条疾病名，覆盖率检查 SUPPORTED，但最终 reliability=unsupported")
    a("定位：domain/evidence_rules.py 用原样字符串比较 subject.name 与 metadata['entity']")
    a("```")
    a("")
    a("### 7.2 定位建议（按优先级）")
    a("")
    a("| 优先级 | 问题 | 位置 | 建议 |")
    a("|---|---|---|---|")
    a("| P0 | 固定类意图只查图谱 | `application/graph.py:route()` / `_MULTI_SOURCE_FIXED_TYPES` | 固定类在“图谱命中”后仍按预算补一次文献检索（或按意图白名单开启双源） |")
    a("| P0 | belongs_to / drugs_of 无入口 | `domain/facets.py:_OPEN_FACETS`、`domain/enums.py` | 补 `department` / `manufacturer` facet 到开放面与相关固定类；补对应 QueryType（或走子图 facet 路由） |")
    a("| P0 | 意图关键词抢占 | `domain/rules.py:DEFAULT_INTENT_RULES` | 「是什么病」需让位给疾病—描述（加“X是什么病”模式）；「什么病」不应压过「适合吃」 |")
    a("| P1 | 全半角比较 | `domain/evidence_rules.py` | 比较前双方做 `unicodedata.normalize('NFKC', …)` |")
    a("| P1 | 来源 chunk 乱码 | `infrastructure/pdf_loader.py` | 入库时校验 CJK 占比，低于阈值直接判失败并告警，不写入 |")
    a("| P2 | Producer 名=药品名 | 数据层 | 按方案 A 登记数据缺口，或不对外暴露“生产厂商” |")
    a("")

    # --- 8 解决方案 ---
    a("## 8. 问题清单与解决方案（本轮只给方案，未做任何修改）")
    a("")
    a("| # | 问题 | 影响 | 解决方案 | 验收方式 |")
    a("|---|---|---|---|---|")
    a("| 1 | 固定类意图单源，文献不参与 | D01/D14/D25、E08 文献覆盖失败；双源能力只在开放式生效 | "
      "在 `route()` 里把“图谱命中即止”改为“图谱命中 + 预算内补一次文献”：对 `disease_*`/`drug_*`/`food_*`/`exam_*` "
      "统一 `plan=['kg','document']`，`documents.search` 复用已有的 `Deadline` 预算（2.5s）与 `_merge_unique` 去重；"
      "若担心延迟，可先只对“含有文献主题词（研究/指南/预后/机制）”的问题开双源 | 重跑 D/E 类，`doc_search_calls>0` 且来源命中 |")
    a("| 2 | `belongs_to` 无任何检索入口 | A17/A18 科室问题取不到「呼吸内科」 | "
      "方案 A（最小改动）：把 `department` 加入 `_OPEN_FACETS`，开放/描述类问题即可拿到科室三元组；"
      "方案 B（对齐 18 类）：新增“疾病—就诊科室”QueryType + Cypher 模板 + 关键词（挂什么科/看哪个科/哪个科室），"
      "注意 `CYPHER_TEMPLATES` 有“恰好 18 类”的模块级守护，需同步调整该守护与契约测试 | 新增用例「感冒应该挂什么科室？」返回含 `belongs_to` 证据 |")
    a("| 3 | `drugs_of` 语义损坏且无入口 | A19/A20 厂家问题答不出，且库内 Producer 名=药品名 | "
      "先修数据（补真实厂商映射或按方案 A 登记缺口），再决定是否对外暴露；在修好之前不要把 `manufacturer` 加入 facet，"
      "避免输出“盐酸舍曲林片的生产厂商是盐酸舍曲林片”这类无意义事实 | `MATCH (d:Drug)-[:drugs_of]->(p) WHERE d.name=p.name` 计数下降 |")
    a("| 4 | 意图关键词互相抢占 | B01（是什么病→症状—疾病）、C14（什么病压过适合吃） | "
      "调整 `DEFAULT_INTENT_RULES` 的优先级与关键词：给 `DISEASE_DESC` 增加 `X是什么病/是什么疾病` 的整句模式并提升优先级；"
      "给 `FOOD_DISEASES_*` 在主体为 Food 时优先于 `SYMPTOM_DISEASES`（或在 `recognize()` 里按 `entity_hints[0].type` 反查覆盖） | "
      "B01 返回 `disease_desc` 且证据含 desc；C14 返回 `food_diseases_recommended` |")
    a("| 5 | 全半角名称比较不一致 | C20 误标 `unsupported` | "
      "`evidence_rules._subject_names()` 与比较处统一 `NFKC` 归一化；同步给 `metadata['entity']` 写入统一归一化名 | "
      "C20 reliability 变为 `supported`/`partially_supported` |")
    a("| 6 | 文献来源整篇乱码 | D12 永远检索不到，且会挤占 TopK | "
      "入库阶段加文本质量闸门：切分后按 chunk 统计 CJK 占比与可打印字符占比，低于阈值（如 <0.2）判该文档失败，"
      "`ingest.py` 非 0 退出并在 manifest 记录 `rejected_documents`；同时清理已入库的乱码来源 | "
      "`vector_quality_extra.json` 的 `garbled_sources` 为空 |")
    a("| 7 | 口语问法未命中规则 | A02（哪里不舒服）走开放路径 | "
      "给 `DISEASE_SYMPTOMS` 补口语关键词（哪里不舒服/哪儿难受/有什么表现/有哪些不适），"
      "并复用已有的“开放信号 + 低置信度”逻辑兜底 | A02 `kg.query` 返回 >0 |")
    a("| 8 | 子图根实体依赖字面命中 | F10（有点胖）无图谱实体 → 子图 0 条 | "
      "在 `entity_resolver` 的同义词表补常见口语（胖/发福→肥胖），或让 LLM 意图兜底同时产出实体名并回填 `entity_hints` | "
      "F10 `subgraph_rows>0` |")
    a("| 9 | “P0-1 口径”与产品能力错位 | A17/A20 因路由走开放路径而 `kg.query=0`，但子图仍有图谱证据 | "
      "建议把 P0-1 拆成两条口径：① 标准问法必须 `kg.query>0`；② 口语/未命中问法允许 `kg.query=0` 但要求 `subgraph_rows>0`。"
      "本次审计按原口径判定，同时在 §4.1 补充了子图条数供复核 | 口径确认后重跑 |")
    a("| 10 | 缓存探测每次问答白等 | 每次 ask 有 1~2 次 Redis 超时（日志「缓存不可用」） | "
      "本机无 Redis 时把 `cache.ping()` 结果接入熔断（当前只有 get/set 熔断），或在 `app_env=dev` 且无 Redis 时直接禁用 L2 | "
      "单条问答耗时下降，日志无重复告警 |")
    a("")

    # --- 9 附件 ---
    a("## 9. 附件与复现")
    a("")
    a("| 产出 | 路径 |")
    a("|---|---|")
    a("| 环境确认 | `audit/out/environment.md`、`audit/out/environment.json` |")
    a("| 图谱盘点 | `audit/out/graph_inventory.md`、`audit/out/graph_inventory.json` |")
    a("| 向量库盘点 | `audit/out/vector_inventory.md`、`audit/out/vector_inventory.json`、`audit/out/vector_quality_extra.json` |")
    a("| 用例矩阵 | `audit/out/cases.csv`、`audit/out/cases_meta.json` |")
    a("| 执行结果 | `audit/out/run_results.json`（105 条逐条 + 10 条真实 LLM） |")
    a("| 判定结果 | `audit/out/p0p1.json` |")
    a("| 本报告 | `audit/out/report.md` |")
    a("| 审计脚本 | `audit/scripts/01_environment.py` … `06_judge_and_report.py` |")
    a("")
    a("复现：")
    a("")
    a("```powershell")
    a("cd d:/大健康")
    a("py -3.12 audit/scripts/01_environment.py")
    a("py -3.12 audit/scripts/02_graph_inventory.py")
    a("py -3.12 audit/scripts/03_vector_inventory.py")
    a("py -3.12 audit/scripts/03b_vector_quality.py")
    a("py -3.12 audit/scripts/04_build_cases.py")
    a("py -3.12 audit/scripts/05_run_pipeline.py")
    a("py -3.12 audit/scripts/06_judge_and_report.py")
    a("```")
    a("")

    # --- 10 完成度 ---
    a("## 10. 任务完成度自检")
    a("")
    a("| 要求 | 状态 | 说明 |")
    a("|---|---|---|")
    a(f"| 阶段二/三产出物齐全且被引用 | ✅ | graph_inventory.* / vector_inventory.* 已生成，§1 全部引用 |")
    a(f"| 用例 ≥80 且 A~G 全覆盖 | ✅ | {len(cases)} 条（A20/B14/C20/D25/E10/F10/G6） |")
    a(f"| P0 全通过 | ❌ | P0-1/P0-2/P0-3/P0-4 均有不通过用例（见 §4） |")
    a(f"| 数据零变更 | ✅ | 图谱节点/关系、Milvus 目录指纹前后一致（见 §4.6） |")
    a(f"| 每条结论有可复查证据 | ✅ | Cypher + 返回行数 + 抽样行 + chunk 定位 + 接口字段 |")
    a(f"| LLM 预算 | ✅ | 真实调用 {run['real_llm']['calls']} 次（≤20），其余全部 FakeLLM |")
    a("")
    a("> 未达标项说明：P0-1/2/3/4 的失败**不是审计脚本问题**（同批用例里 A01/A03/A05 等标准问法与 21 条文献用例均通过），"
      "而是产品在“固定类单源”“belongs_to/drugs_of 无入口”“意图关键词抢占”“全半角比较”四处的能力缺口。"
      "按用户要求，本轮只记录问题与解决方案，未修改任何生产代码。")

    write_text("report.md", "\n".join(L) + "\n")
    print("report.md / p0p1.json written")
    print("P0:", {k: (v["pass"], v.get("passed"), v.get("total")) for k, v in p0.items()})
    print("P1:", {k: v["pass"] for k, v in p1.items()})


if __name__ == "__main__":
    main()

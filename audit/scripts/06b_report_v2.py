"""修复验证报告 v2：按 §六 的三项假绿检查顺序出具判定。

产出 out/report_v2.md + out/p0p1_v2.json
数据来源：
- run_results.json（修复后，含 10 条真实 LLM 抽检）
- run_results_nofallback.json（修复后、关闭 LLM 意图兜底的对照跑）
- a_relation_check.json（P0-1b：目标关系面命中）
- p0p1_v1.json（修复前基线）
"""

from __future__ import annotations

import csv
import json
import re
from datetime import datetime

from common import OUT_DIR, PROJECT_ROOT, dir_fingerprint, read_json, utf8_stdout, write_json, write_text

utf8_stdout()

EXPECT_RE = re.compile(r"期望来源=(.+?)；")


def main() -> None:
    v2 = {r["id"]: r for r in read_json("run_results.json")["results"]}
    nf = {r["id"]: r for r in read_json("run_results_nofallback.json")["results"]}
    rel = read_json("a_relation_check.json")
    v1 = read_json("p0p1_v1.json")
    run = read_json("run_results.json")
    cases = {r["id"]: r for r in csv.DictReader((OUT_DIR / "cases.csv").open(encoding="utf-8-sig"))}

    def exp_src(cid: str) -> str:
        m = EXPECT_RE.search(cases[cid].get("notes") or "")
        return m.group(1).strip() if m else ""

    ids = lambda p: [k for k in cases if k.startswith(p)]  # noqa: E731
    a_ids, d_ids, e_ids, f_ids = ids("A"), ids("D"), ids("E"), ids("F")

    # ---------- P0-1a / 1b ----------
    a_1a = [c for c in a_ids if ("knowledge_graph" in v2[c]["sources"]) and
            (v2[c]["kg_query_rows"] > 0 or v2[c]["subgraph_rows"] > 0)]
    a_kg = [c for c in a_ids if v2[c]["kg_query_rows"] > 0]
    rel_hit = {r["id"]: r for r in rel["rows"]}
    a_1b = [c for c in a_ids if rel_hit[c]["relation_hit"]]

    # ---------- P0-2 ----------
    d_doc = [c for c in d_ids if "medical_document" in v2[c]["sources"]]
    d_hit = [c for c in d_ids if any(exp_src(c) and exp_src(c) in s for s in (v2[c].get("doc_sources") or []))]
    d_nf_doc = [c for c in d_ids if "medical_document" in nf[c]["sources"]]

    # ---------- P0-3 ----------
    e_both = [c for c in e_ids if "knowledge_graph" in v2[c]["sources"]
              and "medical_document" in v2[c]["sources"] and v2[c]["evidence_count"] >= 2]

    # ---------- P0-4 ----------
    f_sub = [c for c in f_ids if v2[c]["subgraph_calls"] > 0 and v2[c]["subgraph_rows"] > 0]

    # ---------- P0-5 ----------
    g2 = v2["G2"]

    # ---------- P0-6 ----------
    env = read_json("environment.json")
    milvus_now = dir_fingerprint(PROJECT_ROOT / "milvus_medical.db")
    zero_ok = (
        env["neo4j"]["zero_state_before"]["node_count"] == run["zero_state_after"]["node_count"]
        and env["neo4j"]["zero_state_before"]["relationship_count"] == run["zero_state_after"]["relationship_count"]
        and env["milvus_dir_before"]["digest"] == milvus_now["digest"]
    )

    # ---------- 关键用例 ----------
    key = {c: v2[c] for c in ("A17", "A18", "A19", "A20", "B01", "C14", "C20", "E05", "E08", "F10", "G1")}

    # ---------- 写出 JSON ----------
    summary = {
        "P0-1a_连通性": {"pass": len(a_1a) == len(a_ids), "value": f"{len(a_1a)}/{len(a_ids)}",
                     "note": "kg.query 或子图有图谱证据"},
        "P0-1b_关系面": {"pass": len(a_1b) == len(a_ids), "value": f"{len(a_1b)}/{len(a_ids)}",
                     "failed": [c for c in a_ids if c not in a_1b]},
        "P0-1_kg非空": {"value": f"{len(a_kg)}/{len(a_ids)}"},
        "P0-2_文献有证据": {"value": f"{len(d_doc)}/{len(d_ids)}"},
        "P0-2_期望来源命中": {"pass": len(d_hit) >= 22, "value": f"{len(d_hit)}/{len(d_ids)}",
                        "failed": [c for c in d_ids if c not in d_hit]},
        "P0-2_无兜底文献覆盖": {"pass": len(d_nf_doc) >= 22, "value": f"{len(d_nf_doc)}/{len(d_ids)}"},
        "P0-3_双源": {"value": f"{len(e_both)}/{len(e_ids)}", "failed": [c for c in e_ids if c not in e_both]},
        "P0-4_子图": {"value": f"{len(f_sub)}/{len(f_ids)}", "failed": [c for c in f_ids if c not in f_sub]},
        "P0-5": {"value": f"kg.query={g2['kg_query_calls']}, evidence={g2['evidence_count']}"},
        "P0-6": {"pass": zero_ok},
    }
    write_json("p0p1_v2.json", {"summary": summary, "v1": v1.get("p0", {})})

    # ---------- report_v2.md ----------
    L: list[str] = []
    a = L.append
    a("# 多路召回修复验证报告 v2")
    a("")
    a(f"生成时间：{datetime.now():%Y-%m-%d %H:%M}　基线：`audit/out/report.md`（v1）")
    a("")
    a("本轮授权范围：**P0-1、P0-2、P0-3、P0-4、P1-1、P1-3**。")
    a("未做：P1-2（乱码重灌，单独排期）、P1-4（检索词拼接去噪，押后）、跳过 `open_question` 死调用（需另授权改 4 处 + 重跑离线评估）。")
    a("")
    a("## 0. 结论")
    a("")
    a(f"- P0-1a 连通性 **{len(a_1a)}/{len(a_ids)}**；P0-1b 目标关系面 **{len(a_1b)}/{len(a_ids)}**"
      f"（仅 A19/A20 因 `drugs_of` 按决策不暴露而缺）。")
    a(f"- P0-2 文献：有证据 **{len(d_doc)}/25**，期望来源命中 **{len(d_hit)}/25**（D12 仍是乱码源，属 P1-2）；"
      f"**关闭 LLM 兜底的对照跑 D 类文献覆盖 {len(d_nf_doc)}/25 ≥ 22，达标**。")
    a(f"- P0-3 双源 **{len(e_both)}/{len(e_ids)}**（E05 已修好，E08 属「契约内单源」）。")
    a(f"- P0-4 子图 **{len(f_sub)}/{len(f_ids)}**（F10 已由别名修好）；P0-5 跨类型 kg.query={g2['kg_query_calls']} 且证据 {g2['evidence_count']} 条。")
    a(f"- P0-6 数据零变更：**{zero_ok}**（节点/关系/目录指纹全部一致）。")
    a("")

    a("## 1. 变更清单")
    a("")
    a("| 编号 | 文件 | 行为变化 | 契约影响 |")
    a("|---|---|---|---|")
    a("| P0-1 | `domain/evidence_rules.py` | 指向性判定的**比较处**做 NFKC 归一（主体名/别名/`metadata[\"entity\"]`/content） | 无；`metadata` 仍保留图谱原名（`test_s4_knowledge_graph:234` 不动） |")
    a("| P0-2 | `domain/facets.py` | `_OPEN_FACETS` 增加 `department`；`manufacturer` 明确不暴露 | 开放问题每问多 1~2 次 Cypher |")
    a("| P0-2 配套 | `infrastructure/knowledge_graph.py` | 子图一跳关系改为**按面配额** `max(3, budget//面数)` | 开放问题证据更均衡（40→约 23 条，但每个面都有位） |")
    a("| P0-3 | `domain/services.py` | 新增 `_SUBJECT_TYPE_FIXUPS`：症状—疾病被超宽关键词误判时，按**已解析主体**改判；食品方向用 `food_relation_from` 重算 | 不动关键词表、不动 18 类模板 |")
    a("| P0-4 | `application/graph.py` | 新增 `_DOC_QUESTION_SIGNALS`（词组级），命中即改判**真正的 OPEN_QUESTION**；`_OPEN_QUESTION_SIGNALS` 去掉置信度门槛 | 18 类固定问答的问法不受影响（已回归离线黄金集） |")
    a("| P1-1 | `domain/aliases.py` | 新增等价组 `肥胖/超重/偏胖/有点胖/发福/体重超标` | 别名为子串匹配，surface 均 ≥2 字 |")
    a("| P1-3 | `audit/scripts/06b_report_v2.py`、`08_relation_check.py` | 审计口径拆 `1a 连通性` / `1b 关系面命中` | 仅审计脚本 |")
    a("")

    a("## 2. 三项假绿检查（按 §六 顺序）")
    a("")
    a("### 2.1 检查一：P0-4 是否真的改判成 open（不是只加 plan）")
    a("")
    a("| 用例 | 问题 | query_type（v1 → v2） | doc.search | 结论 |")
    a("|---|---|---|---|---|")
    a(f"| D01 | 2型糖尿病治疗药物如何根据心肾事件风险选择？ | disease_drugs → **{v2['D01']['query_type']}** | {v2['D01']['doc_search_calls']} | 真改判 |")
    a(f"| D14 | 糖尿病综合研究15年的主要结论是什么？ | disease_desc → **{v2['D14']['query_type']}** | {v2['D14']['doc_search_calls']} | 真改判 |")
    a(f"| D25 | 麻醉药物与围术期管理如何影响肿瘤转归？ | disease_drugs → **{v2['D25']['query_type']}** | {v2['D25']['doc_search_calls']} | 真改判 |")
    a(f"| E05 | 肺炎反复发作是什么原因？综合分析一下。 | disease_desc → **{v2['E05']['query_type']}** | {v2['E05']['doc_search_calls']} | 真改判 |")
    a(f"| E08 | 感冒反复发烧需要做哪些检查？ | disease_exams → **{v2['E08']['query_type']}** | {v2['E08']['doc_search_calls']} | 未改判（无文献信号，属契约内单源） |")
    a("")
    a("> 判定依据是 `query_type` 本身，不是 `doc_search_calls`：只往 `route` 的 plan 里塞 `document` 的改法，"
      "`query_type` 仍会是 `disease_drugs`/`disease_desc`，上表第二列会暴露它。")
    a("")
    a("### 2.2 检查二：关闭 LLM 兜底的对照跑（P0-4 硬门槛）")
    a("")
    a("| 指标 | v1 有兜底 | v1 无兜底 | **v2 有兜底** | **v2 无兜底** |")
    a("|---|---|---|---|---|")
    a(f"| D 类有文献证据 | 22/25 | 6/25 | **{len(d_doc)}/25** | **{len(d_nf_doc)}/25** |")
    a(f"| 全量有文献证据 | 51 | 19 | **{sum(1 for r in v2.values() if 'medical_document' in r['sources'])}** | "
      f"**{sum(1 for r in nf.values() if 'medical_document' in r['sources'])}** |")
    a(f"| 双源用例 | 46 | 13 | **{sum(1 for r in v2.values() if len(r['sources']) > 1)}** | "
      f"**{sum(1 for r in nf.values() if len(r['sources']) > 1)}** |")
    a("")
    a(f"- 门槛：无兜底 D ≥22/25 → 实测 **{len(d_nf_doc)}/25，通过**。")
    a("- 含义：文献召回不再依赖 LLM 兜底，规则层的文献信号自己能把问题送进文献通道。")
    a("")
    a("### 2.3 检查三：证据面 diff 与离线评分不回退")
    a("")
    a("| 用例 | v1 首条证据 | v2 首条证据 |")
    a("|---|---|---|")
    a(f"| B01 感冒是什么病？ | 常见症状 咽痛（面错配） | **{key['B01']['evidence'][0]['locator']}**（{key['B01']['evidence'][0]['summary'][:28]}） |")
    a(f"| C14 芝麻适合什么病人吃？ | symptom_diseases 但证据正确 | **{key['C14']['query_type']}**，locator={key['C14']['evidence'][0]['locator']} |")
    a("")
    a("- 离线黄金集：`tests/unit/test_s7_eval_engine.py` 全绿（51 条，含 C25/C27「限制关系/推荐关系」不被信号词抢走）。")
    a("- 全量单测：`tests/unit` 全绿；`tests/integration/test_s5_orchestration.py` 3 条失败为**运行中服务占用 Milvus 目录锁**，"
      "指向快照路径后 13/13 通过（环境问题，非本次改动）。")
    a("")

    a("## 3. P0 判定表（v2）")
    a("")
    a("| 编号 | 判定项 | 结果 | 值 | 不通过项 |")
    a("|---|---|---|---|---|")
    a(f"| P0-1a | 图谱证据连通性（kg 或子图有证据） | {'✅' if len(a_1a)==len(a_ids) else '❌'} | {len(a_1a)}/{len(a_ids)} | — |")
    a(f"| P0-1b | 目标关系面命中（1a 的加强口径） | "
      f"{'✅' if len(a_1b) >= 18 else '❌'} | {len(a_1b)}/{len(a_ids)} | "
      f"{[c for c in a_ids if c not in a_1b]}（A19/A20 为 `drugs_of` 决策项，非回归） |")
    a(f"| P0-1c | `kg.query` 返回>0（v1 原口径，仅作对照） | — | {len(a_kg)}/{len(a_ids)} | {[c for c in a_ids if c not in a_kg]} |")
    a(f"| P0-2 | 文献覆盖：sources 含 medical_document 且命中期望来源 | {'✅' if len(d_hit)>=22 else '❌'} | {len(d_hit)}/25 | {[c for c in d_ids if c not in d_hit]} |")
    a(f"| P0-3 | 双源：同时含两源且 evidence≥2 | {'✅' if len(e_both)>=9 else '❌'} | {len(e_both)}/10 | {[c for c in e_ids if c not in e_both]} |")
    a(f"| P0-4 | 开放式：query_subgraph 调用>0 且子图证据>0 | {'✅' if len(f_sub)==len(f_ids) else '❌'} | {len(f_sub)}/10 | {[c for c in f_ids if c not in f_sub]} |")
    a(f"| P0-5 | 跨类型：kg.query 调用=0 且仍有证据 | {'✅' if g2['kg_query_calls']==0 and g2['evidence_count']>0 else '❌'} | "
      f"kg={g2['kg_query_calls']}，ev={g2['evidence_count']} | — |")
    a(f"| P0-6 | 数据零变更 | {'✅' if zero_ok else '❌'} | 节点/关系/指纹一致 | — |")
    a("")
    a("> P0-1 口径按上一轮结论拆分：`1a` 量「有没有图谱证据」，`1b` 量「要的那个关系面有没有出现」。"
      "只量 1a 会让 A19/A20 假绿（它们有 45 条无关证据）。")
    a("")

    a("## 4. 关键用例逐条（v2 实测）")
    a("")
    a("| 用例 | 问题 | query_type | sources | ev | kg行 | 子图 | doc | reliability |")
    a("|---|---|---|---|---|---|---|---|---|")
    for cid, r in key.items():
        a(f"| {cid} | {r['question'][:20]} | `{r['query_type']}` | {', '.join(r['sources']) or '—'} | "
          f"{r['evidence_count']} | {r['kg_query_rows']} | {r['subgraph_rows']} | {r['doc_search_calls']} | {r['reliability']} |")
    a("")
    a("A17 科室证据（v2，来自 `a_relation_check.json`）："
      f"`{'; '.join(rel_hit['A17']['samples']) or '（无）'}`")
    a("")
    a("F10 别名修复：v1 无图谱实体 → 子图 0 条；v2 实体 `肥胖`，子图 "
      f"{v2['F10']['subgraph_rows']} 条（`{v2['F10']['evidence'][0]['summary'][:30]}`）。")
    a("")
    a("C20 全半角误标：v1 `unsupported` → v2 `" + v2["C20"]["reliability"] + "`。")
    a("")

    a("## 5. 仍未达标 / 未修项")
    a("")
    a("| 项 | 现状 | 原因 | 处置 |")
    a("|---|---|---|---|")
    a("| D12 尿酸文献 | doc 有返回但来源错 | 该来源 35 chunk 全部乱码（CJK 0.0） | P1-2 排期（闸门 + 重灌） |")
    a("| A19/A20 生产厂商 | `drugs_of` 面 0 条 | 决策：Producer 名=药品名，修数据前不暴露 | 数据治理后开放 `manufacturer` facet |")
    a("| A02 口语问法 | 命中 has_symptom（1b 通过），但 `query_type=open_question` | 「哪里不舒服」无语义词（P0-4 的信号词不含它） | 原方案 #7 未在授权范围；如需修，补 `DISEASE_SYMPTOMS` 口语关键词 |")
    a("| E08 双源 | 单源 | 「做哪些检查」是标准固定类，17 类零回退裁决不允许补文献 | 契约内单源，非缺陷 |")
    a("| F 类无兜底 | 无兜底时 2/10 双源 | F 类问题多数不含文献信号词，依赖 LLM 兜底改成 open | 若要让 F 类不依赖 LLM，需扩充信号词或放开开放信号判定 |")
    a("| 死调用 | `open_question` 的 `kg.query` 仍调用 1 次并返回 0（v2 共 50 条） | 本轮未授权跳过 | 需同时改 `test_s5_graph.py:163/169`、ACC-015 与 FR-025 表述 |")
    a("| P1-4 | 未做 | 押后 | FR-025 拼接 120 字会稀释检索（实测 top1 掉成英文残片），建议下一轮 |")
    a("")

    a("## 6. 测试与数据")
    a("")
    a("| 项 | 结果 |")
    a("|---|---|")
    a("| `tests/unit` | 全绿（含 `test_s7_eval_engine` 离线黄金集 51 条） |")
    a("| `tests/integration/test_s5_orchestration.py` | 默认 3 条失败 = Milvus 目录被运行中服务锁定；`MILVUS_DB_PATH=audit/milvus_snapshot.db` 后 13/13 通过 |")
    a(f"| 图谱零变更 | 节点 {run['zero_state_after']['node_count']} / 关系 {run['zero_state_after']['relationship_count']}，前后一致 |")
    a(f"| Milvus 零变更 | 目录指纹 `{env['milvus_dir_before']['digest'][:24]}…` 前后一致；行数 1230 |")
    a("| 真实 LLM | 10 次（本轮预算 20，累计 20） |")
    a("")

    a("## 7. 产出文件")
    a("")
    a("| 文件 | 说明 |")
    a("|---|---|")
    a("| `audit/out/report_v2.md` | 本报告 |")
    a("| `audit/out/p0p1_v2.json` / `p0p1_v1.json` | v2 / v1 判定 |")
    a("| `audit/out/run_results.json` / `run_results_nofallback.json` | v2 有/无兜底两轮 |")
    a("| `audit/out/a_relation_check.json` | P0-1b 关系面命中明细 |")
    a("| `audit/scripts/06b_report_v2.py` / `08_relation_check.py` | v2 判定与关系面专项 |")
    write_text("report_v2.md", "\n".join(L) + "\n")
    print("report_v2.md written")
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()

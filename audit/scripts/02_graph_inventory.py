"""阶段二：图谱全量盘点（只读，Neo4jReadOnlyClient）。

产出 out/graph_inventory.json + out/graph_inventory.md
每条结论都带：参数化 Cypher、返回行数、抽样行。
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime

from common import (
    graph_zero_state,
    neo4j_client,
    utf8_stdout,
    write_json,
    write_text,
)

utf8_stdout()

REQUIRED_RELATIONS = [
    "has_symptom", "acompany_with", "command_drug", "recommand_drug",
    "do_eat", "recommand_eat", "no_eat", "need_check", "belongs_to", "drugs_of",
]
LABELS = ["Disease", "Symptom", "Drug", "Food", "Check", "Department", "Producer"]
PROPS = ["name", "desc", "cause", "prevent", "cure_way", "cure_lasttime",
         "cure_prob", "easy_get", "cure_department"]
PROP_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
PLACEHOLDERS = ["—", "–", "-", "－", "N/A", "n/a", "NA", "无", "null", "None"]


class Recorder:
    """记录每条查询的证据（cypher / params / rows / 抽样）。"""

    def __init__(self, client):
        self.client = client
        self.items: list[dict] = []

    def run(self, name: str, cypher: str, params: dict | None = None, sample: int = 5) -> list[dict]:
        t0 = time.perf_counter()
        rows = self.client.query(cypher, params or {})
        ms = round((time.perf_counter() - t0) * 1000, 1)
        self.items.append(
            {
                "name": name,
                "cypher": cypher,
                "params": params or {},
                "row_count": len(rows),
                "elapsed_ms": ms,
                "sample_rows": rows[:sample],
            }
        )
        return rows


def main() -> None:
    started = datetime.now().isoformat(timespec="seconds")
    client = neo4j_client()
    rec = Recorder(client)
    out: dict = {"started_at": started, "database": client.database}

    out["zero_state_before"] = graph_zero_state(client)

    # ---------- 2.1 标签清单 ----------
    label_rows = rec.run(
        "2.1a 标签清单（原始 labels(n)）",
        "MATCH (n) RETURN labels(n) AS l, count(*) AS c ORDER BY c DESC",
        sample=20,
    )
    unwind_rows = rec.run(
        "2.1b 标签粒度计数（UNWIND labels）",
        "MATCH (n) UNWIND labels(n) AS l RETURN l AS label, count(*) AS c ORDER BY c DESC",
        sample=20,
    )
    mono = []
    for row in label_rows:
        labs = row["l"] or []
        mono.append({"labels": labs, "count": row["c"]})
    out["labels"] = {
        "distinct_label_sets": mono,
        "label_count": len({l for m in mono for l in m["labels"]}),
        "per_label": {r["label"]: r["c"] for r in unwind_rows},
        "multi_label_sets": [m for m in mono if len(m["labels"]) != 1],
    }
    per_label = out["labels"]["per_label"]
    missing_labels = [l for l in LABELS if l not in per_label]

    # ---------- 2.2 关系清单 + 方向 ----------
    rel_rows = rec.run(
        "2.2a 关系类型清单",
        "MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS c ORDER BY c DESC",
        sample=20,
    )
    out["relations"] = {r["t"]: r["c"] for r in rel_rows}
    missing_relations = [r for r in REQUIRED_RELATIONS if r not in out["relations"]]

    dir_rows = rec.run(
        "2.2b 关系方向统计（起点标签→终点标签）",
        "MATCH (a)-[r]->(b) "
        "RETURN labels(a) AS start_labels, type(r) AS rel, labels(b) AS end_labels, count(*) AS c "
        "ORDER BY c DESC",
        sample=12,
    )
    direction_counts = []
    for row in dir_rows:
        direction_counts.append(
            {
                "start": "|".join(row["start_labels"] or []),
                "rel": row["rel"],
                "end": "|".join(row["end_labels"] or []),
                "count": row["c"],
            }
        )
    out["direction_counts"] = direction_counts

    covered_rel = {d["rel"] for d in direction_counts}
    rel_dirs: dict[str, list[dict]] = {}
    for d in direction_counts:
        rel_dirs.setdefault(d["rel"], []).append(
            {"start": d["start"], "end": d["end"], "count": d["count"]}
        )
    out["relation_directions"] = rel_dirs
    for rel in REQUIRED_RELATIONS:
        out.setdefault("required_relation_status", {})[rel] = {
            "present": rel in out["relations"],
            "total": out["relations"].get(rel, 0),
            "directions": rel_dirs.get(rel, []),
        }

    # ---------- 2.3 Disease 属性清单与非空率 ----------
    prop_rows = rec.run(
        "2.3a Disease 属性键清单",
        "MATCH (d:Disease) UNWIND keys(d) AS k RETURN k AS prop, count(*) AS c ORDER BY c DESC",
        sample=20,
    )
    total_disease = int(
        rec.run("2.3b Disease 节点总数", "MATCH (d:Disease) RETURN count(d) AS c")[0]["c"]
    )
    properties = {}
    for row in prop_rows:
        prop = row["prop"]
        if not PROP_RE.match(str(prop)):
            properties[prop] = {"error": "属性名未通过白名单校验，跳过统计"}
            continue
        stats = rec.run(
            f"2.3c 属性非空率 {prop}",
            "MATCH (d:Disease) "
            f"RETURN count(d) AS total, "
            f"sum(CASE WHEN d.{prop} IS NULL THEN 1 ELSE 0 END) AS null_cnt, "
            f"sum(CASE WHEN d.{prop} IS NOT NULL AND trim(toString(d.{prop})) = '' THEN 1 ELSE 0 END) AS blank_cnt, "
            f"sum(CASE WHEN d.{prop} IS NOT NULL AND trim(toString(d.{prop})) IN $placeholders THEN 1 ELSE 0 END) AS placeholder_cnt",
            {"placeholders": PLACEHOLDERS},
        )[0]
        total = int(stats["total"] or 0)
        null_cnt = int(stats["null_cnt"] or 0)
        blank_cnt = int(stats["blank_cnt"] or 0)
        ph_cnt = int(stats["placeholder_cnt"] or 0)
        filled = total - null_cnt - blank_cnt - ph_cnt
        sample_vals = rec.run(
            f"2.3d 属性抽样 {prop}",
            "MATCH (d:Disease) WHERE d." + prop + " IS NOT NULL "
            f"RETURN d.name AS name, toString(d.{prop}) AS value ORDER BY d.name LIMIT 3",
            sample=3,
        )
        properties[prop] = {
            "total": total,
            "null": null_cnt,
            "blank": blank_cnt,
            "placeholder": ph_cnt,
            "filled": filled,
            "non_null_rate": round(filled / total, 4) if total else 0.0,
            "distinct_values": int(
                rec.run(
                    f"2.3e 属性基数 {prop}",
                    f"MATCH (d:Disease) WHERE d.{prop} IS NOT NULL "
                    f"RETURN count(DISTINCT toString(d.{prop})) AS c",
                )[0]["c"]
            ),
            "samples": sample_vals,
        }
    out["properties"] = {
        "label": "Disease",
        "total_nodes": total_disease,
        "keys_seen": [r["prop"] for r in prop_rows],
        "expected": PROPS,
        "missing_expected": [p for p in PROPS if p not in {r["prop"] for r in prop_rows}],
        "detail": properties,
    }

    # ---------- 2.4 名称抽样 + 关键名称定位 ----------
    names: dict[str, list[str]] = {}
    for label in LABELS:
        if label not in per_label:
            names[label] = []
            continue
        rows = rec.run(
            f"2.4 名称抽样 {label}",
            f"MATCH (n:{label}) WHERE n.name IS NOT NULL "
            "RETURN n.name AS name ORDER BY rand() LIMIT 20",
            sample=20,
        )
        names[label] = [r["name"] for r in rows]
    out["samples"] = {"names": names}

    key_rows = rec.run(
        "2.4b 关键名称定位",
        "MATCH (n) WHERE n.name IN $names "
        "RETURN n.name AS name, labels(n) AS labels, "
        "       size([(n)--() | 1]) AS degree ORDER BY n.name",
        {"names": ["发热", "发烧", "感冒"]},
        sample=20,
    )
    out["samples"]["key_names"] = key_rows
    out["samples"]["key_name_summary"] = {
        k: [{"labels": r["labels"], "degree": r["degree"]} for r in key_rows if r["name"] == k]
        for k in ["发热", "发烧", "感冒"]
    }

    # 近似名称（包含关系）兜底定位
    like_rows = rec.run(
        "2.4c 关键名称模糊定位（CONTAINS）",
        "MATCH (n) WHERE n.name CONTAINS $kw "
        "RETURN n.name AS name, labels(n) AS labels, "
        "       size([(n)--() | 1]) AS degree ORDER BY degree DESC LIMIT 12",
        {"kw": "发烧"},
        sample=12,
    )
    out["samples"]["key_names_contains_fever"] = like_rows

    # ---------- 2.5 关系抽样（10 × 5 三元组） ----------
    triples: dict[str, list[dict]] = {}
    for rel in REQUIRED_RELATIONS:
        rows = rec.run(
            f"2.5 三元组抽样 {rel}",
            f"MATCH (a)-[r:{rel}]->(b) WHERE a.name IS NOT NULL AND b.name IS NOT NULL "
            "RETURN a.name AS subject, labels(a) AS subject_labels, "
            "       type(r) AS relation, b.name AS object, labels(b) AS object_labels "
            "ORDER BY rand() LIMIT 5",
            sample=5,
        )
        triples[rel] = rows
    out["samples"]["triples"] = triples

    # ---------- 2.6 数据质量 ----------
    quality: dict = {}
    empty_name = {}
    for label in LABELS:
        if label not in per_label:
            empty_name[label] = 0
            continue
        empty_name[label] = int(
            rec.run(
                f"2.6a 空名节点 {label}",
                f"MATCH (n:{label}) WHERE n.name IS NULL OR trim(toString(n.name)) = '' "
                "RETURN count(n) AS c",
            )[0]["c"]
        )
    quality["empty_or_null_name"] = empty_name

    ph_total = {}
    for label in LABELS:
        if label not in per_label:
            ph_total[label] = 0
            continue
        ph_total[label] = int(
            rec.run(
                f"2.6b 占位符名 {label}",
                f"MATCH (n:{label}) WHERE toString(n.name) IN $placeholders "
                "RETURN count(n) AS c",
                {"placeholders": PLACEHOLDERS},
            )[0]["c"]
        )
    quality["placeholder_name"] = ph_total

    dup = {}
    dup_detail = {}
    for label in LABELS:
        if label not in per_label:
            dup[label] = 0
            dup_detail[label] = []
            continue
        rows = rec.run(
            f"2.6c 重名节点 {label}",
            f"MATCH (n:{label}) WHERE n.name IS NOT NULL "
            "WITH n.name AS name, count(*) AS c WHERE c > 1 "
            "RETURN name, c ORDER BY c DESC, name LIMIT 10",
            sample=10,
        )
        dup_detail[label] = rows
        dup[label] = int(
            rec.run(
                f"2.6d 重名总数 {label}",
                f"MATCH (n:{label}) WHERE n.name IS NOT NULL "
                "WITH n.name AS name, count(*) AS c WHERE c > 1 RETURN count(*) AS c",
            )[0]["c"]
        )
    quality["duplicate_name_groups"] = dup
    quality["duplicate_name_detail"] = dup_detail

    single = {}
    single_sample = {}
    for label in LABELS:
        if label not in per_label:
            single[label] = 0
            single_sample[label] = []
            continue
        single[label] = int(
            rec.run(
                f"2.6e 单字名称 {label}",
                f"MATCH (n:{label}) WHERE size(toString(n.name)) = 1 RETURN count(n) AS c",
            )[0]["c"]
        )
        single_sample[label] = rec.run(
            f"2.6f 单字名称抽样 {label}",
            f"MATCH (n:{label}) WHERE size(toString(n.name)) = 1 "
            "RETURN n.name AS name ORDER BY name LIMIT 10",
            sample=10,
        )
    quality["single_char_name"] = single
    quality["single_char_samples"] = single_sample

    # 孤立节点（无任何关系）—— 对"图谱有节点但取不到证据"的定位很关键
    isolated = {}
    for label in LABELS:
        if label not in per_label:
            isolated[label] = 0
            continue
        isolated[label] = int(
            rec.run(
                f"2.6g 孤立节点 {label}",
                f"MATCH (n:{label}) WHERE NOT (n)--() RETURN count(n) AS c",
            )[0]["c"]
        )
    quality["isolated_nodes"] = isolated

    out["quality"] = quality

    # ---------- 零变更校验 ----------
    out["zero_state_after"] = graph_zero_state(client)
    out["zero_change"] = out["zero_state_before"] == out["zero_state_after"]
    out["queries"] = rec.items
    out["finished_at"] = datetime.now().isoformat(timespec="seconds")
    out["missing_labels"] = missing_labels
    out["missing_relations"] = missing_relations
    write_json("graph_inventory.json", out)

    # ---------- 人读版 ----------
    lines: list[str] = []
    a = lines.append
    a("# 阶段二 · 知识图谱全量盘点（只读）")
    a("")
    a(f"采集时间：{started}　库：`{client.database}`　来源：`Neo4jReadOnlyClient`（READ_ACCESS 会话）")
    a("")
    a("## 0. 规模与零写入基线")
    a("")
    a("| 项 | 前 | 后 | 一致 |")
    a("|---|---|---|---|")
    b, af = out["zero_state_before"], out["zero_state_after"]
    a(f"| 节点数 `MATCH (n) RETURN count(n)` | {b['node_count']} | {af['node_count']} | {b['node_count']==af['node_count']} |")
    a(f"| 关系数 `MATCH ()-[r]->() RETURN count(r)` | {b['relationship_count']} | {af['relationship_count']} | {b['relationship_count']==af['relationship_count']} |")
    a(f"| 标签数 `CALL db.labels()` | {b['label_count']} | {af['label_count']} | {b['label_count']==af['label_count']} |")
    a("")
    a("## 2.1 标签清单")
    a("")
    a("Cypher：`MATCH (n) RETURN labels(n) AS l, count(*) AS c ORDER BY c DESC`")
    a("")
    a("| 标签 | 节点数 |")
    a("|---|---|")
    for label, c in sorted(per_label.items(), key=lambda kv: -kv[1]):
        a(f"| {label} | {c} |")
    a("")
    a(f"标签共 **{out['labels']['label_count']}** 类；缺失标签：{missing_labels or '无'}；"
      f"多标签节点组：{out['labels']['multi_label_sets'] or '无'}")
    a("")
    a("## 2.2 关系清单（10 种必需关系）")
    a("")
    a("Cypher：`MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS c`")
    a("")
    a("| 关系 | 总数 | 起点→终点（计数） |")
    a("|---|---|---|")
    for rel in REQUIRED_RELATIONS:
        st = out["required_relation_status"][rel]
        dirs = "；".join(f"{d['start']}→{d['end']}（{d['count']}）" for d in st["directions"]) or "**缺失**"
        flag = "" if st["present"] else " ❌"
        a(f"| `{rel}`{flag} | {st['total']} | {dirs} |")
    other = {k: v for k, v in out["relations"].items() if k not in REQUIRED_RELATIONS}
    a("")
    a(f"库内全部关系类型 {len(out['relations'])} 种；必需 10 种缺失：**{missing_relations or '无'}**；"
      f"额外关系：{json.dumps(other, ensure_ascii=False)}")
    a("")
    a("Cypher（方向）：`MATCH (a)-[r]->(b) RETURN labels(a), type(r), labels(b), count(*)`")
    a("")
    a("## 2.3 Disease 属性非空率")
    a("")
    a(f"Disease 节点总数 **{total_disease}**；属性键：{', '.join(out['properties']['keys_seen'])}")
    a("")
    a("| 属性 | 非空率 | 非空 | 空串 | 占位符 | NULL | 基数 |")
    a("|---|---|---|---|---|---|---|")
    for p in out["properties"]["keys_seen"]:
        d = properties.get(p, {})
        if "non_null_rate" not in d:
            continue
        a(f"| `{p}` | {d['non_null_rate']*100:.2f}% | {d['filled']} | {d['blank']} | "
          f"{d['placeholder']} | {d['null']} | {d['distinct_values']} |")
    a("")
    a(f"期望属性缺失：{out['properties']['missing_expected'] or '无'}")
    a("")
    a("## 2.4 名称抽样（每类 20 个，`ORDER BY rand()` 随机）")
    a("")
    for label in LABELS:
        vals = names.get(label) or []
        a(f"- **{label}**（{len(vals)}）：{'、'.join(vals)}")
    a("")
    a("### 关键名称定位（2.4 专项）")
    a("")
    a("Cypher：`MATCH (n) WHERE n.name IN $names RETURN n.name, labels(n), size([(n)--()|1])`")
    a("")
    a("| 名称 | 所在标签 | 度数 |")
    a("|---|---|---|")
    for k in ["发热", "发烧", "感冒"]:
        hits = out["samples"]["key_name_summary"][k]
        if not hits:
            a(f"| {k} | **不存在** | 0 |")
        for h in hits:
            a(f"| {k} | {', '.join(h['labels'])} | {h['degree']} |")
    a("")
    a(f"补充：`MATCH (n) WHERE n.name CONTAINS '发烧'` 命中 {len(like_rows)} 条："
      + ("、".join(f"{r['name']}({','.join(r['labels'])})" for r in like_rows) or "无"))
    a("")
    a("## 2.5 关系抽样（10 关系 × 5 组 = 50 组三元组）")
    a("")
    a("| 关系 | 主体 | 客体 |")
    a("|---|---|---|")
    for rel in REQUIRED_RELATIONS:
        for t in triples.get(rel, []):
            a(f"| `{rel}` | {t['subject']}（{','.join(t['subject_labels'])}） | {t['object']}（{','.join(t['object_labels'])}） |")
    a("")
    a("## 2.6 数据质量")
    a("")
    a("| 标签 | 空/NULL 名 | 占位符名 | 重名组 | 单字名 | 孤立节点 |")
    a("|---|---|---|---|---|---|")
    for label in LABELS:
        a(f"| {label} | {empty_name.get(label, '-')} | {ph_total.get(label, '-')} | "
          f"{dup.get(label, '-')} | {single.get(label, '-')} | {isolated.get(label, '-')} |")
    a("")
    dup_show = {k: v for k, v in dup_detail.items() if v}
    a(f"重名样例：{json.dumps(dup_show, ensure_ascii=False)}")
    a("")
    a("## 附：查询清单（可复查）")
    a("")
    a("| # | 查询 | 返回行数 | 耗时(ms) |")
    a("|---|---|---|---|")
    for i, q in enumerate(rec.items, 1):
        a(f"| {i} | {q['name']} | {q['row_count']} | {q['elapsed_ms']} |")
    a("")
    a("完整 Cypher / 参数 / 抽样行见 `audit/out/graph_inventory.json` 的 `queries` 字段。")
    write_text("graph_inventory.md", "\n".join(lines) + "\n")
    print("graph_inventory.json / graph_inventory.md written")
    print("labels:", out["labels"]["per_label"])
    print("relations:", len(out["relations"]), "missing:", missing_relations)
    print("zero_change:", out["zero_change"])


if __name__ == "__main__":
    main()

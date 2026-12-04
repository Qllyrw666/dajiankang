"""只读探针：验证三条「组合链」在真实图谱上是否可达、代价多大。

定位：S8a 之前的**数据核对**，不是功能代码。
- 只发 ``MATCH ... RETURN``，全部参数化；复用 ``Neo4jReadOnlyClient``（自带写语句拦截）；
- 不写库、不改任何业务模块、不读缓存、不调 LLM；
- 结果同时落 ``eval/reports/chain_probe_<ts>.json``，答辩引用数字时有出处。

用法::

    .venv\\Scripts\\python.exe scripts\\probe_chain.py

判定口径：
- Chain 1 疾病→药→（反查）其他病：第二跳用「药名」做输入，输入来自第一跳输出；
- Chain 2 疾病→并发症→症状：同上；
- Chain 3 症状→疾病→科室：起点是症状，第二跳是疾病→科室；
- 同时核对第二跳证据的 ``metadata["entity"]``——决定是否必须改写成根实体。
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# Windows 控制台默认 GBK，中文与符号会直接抛 UnicodeEncodeError
try:  # pragma: no cover - 仅运行期兜底
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

from contexts.medical_qa.domain.enums import EntityType, QueryType  # noqa: E402
from contexts.medical_qa.domain.value_objects import HealthEntity, Intent  # noqa: E402
from contexts.medical_qa.infrastructure.knowledge_graph import (  # noqa: E402
    Neo4jKnowledgeGraphAdapter,
)
from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient  # noqa: E402

#: 每个探针跑几遍取中位数（本机 Neo4j 毫秒级，3 遍足够）
REPEATS = 3
#: 组合链只对前 N 个中间实体做第二跳（与 S8a 的预算一致）
TOP_N = 2
#: 第一跳多取 1 条，用于判断「是否还有更多」
HOP1_LIMIT = 6
#: 第二跳每个中间实体最多取几条
PER_MID = 5

_Q_DRUGS = """
MATCH (d:Disease {name:$name})-[:command_drug|recommand_drug]->(m:Drug)
RETURN DISTINCT m.name AS mid
ORDER BY mid
LIMIT $k
"""

_Q_DRUG_DISEASES = """
MATCH (m:Drug {name:$mid})<-[:command_drug|recommand_drug]-(d:Disease)
WHERE d.name <> $name
RETURN DISTINCT d.name AS target
LIMIT $k
"""

_Q_COMPLICATIONS = """
MATCH (d:Disease {name:$name})-[:acompany_with]->(c:Disease)
RETURN DISTINCT c.name AS mid
ORDER BY mid
LIMIT $k
"""

_Q_DISEASE_SYMPTOMS = """
MATCH (c:Disease {name:$mid})-[:has_symptom]->(s:Symptom)
RETURN DISTINCT s.name AS target
LIMIT $k
"""

_Q_SYMPTOM_DISEASES = """
MATCH (d:Disease)-[:has_symptom]->(s:Symptom {name:$name})
RETURN DISTINCT d.name AS mid
ORDER BY mid
LIMIT $k
"""

_Q_DISEASE_DEPARTMENT = """
MATCH (d:Disease {name:$mid})-[:belongs_to]->(dep:Department)
RETURN DISTINCT dep.name AS target
LIMIT $k
"""


def _timed(fn, *args, **kwargs):
    """跑 REPEATS 遍，返回 (结果, 中位毫秒)。"""
    samples: list[float] = []
    result = None
    for _ in range(REPEATS):
        started = time.perf_counter()
        result = fn(*args, **kwargs)
        samples.append((time.perf_counter() - started) * 1000.0)
    return result, round(statistics.median(samples), 2)


def _col(rows, key: str) -> list[str]:
    return [str(row[key]) for row in rows or [] if row and row.get(key)]


def probe_chain(client, name: str, hop1_cypher: str, hop2_cypher: str) -> dict:
    """通用两跳探针：hop1 取中间实体 → 前 TOP_N 个 → hop2 取目标实体。"""
    rows1, ms1 = _timed(client.query, hop1_cypher, {"name": name, "k": HOP1_LIMIT + 1})
    mids_all = _col(rows1, "mid")
    has_more = len(mids_all) > HOP1_LIMIT
    mids = mids_all[:HOP1_LIMIT]

    per_mid: dict[str, list[str]] = {}
    ms2_total = 0.0
    for mid in mids[:TOP_N]:
        rows2, ms2 = _timed(client.query, hop2_cypher, {"name": name, "mid": mid, "k": PER_MID})
        ms2_total += ms2
        per_mid[mid] = _col(rows2, "target")

    flat = [t for targets in per_mid.values() for t in targets]
    distinct = list(dict.fromkeys(flat))
    return {
        "entity": name,
        "hop1": len(mids),
        "hop1_has_more": has_more,
        "hop2_distinct": len(distinct),
        "hop2_per_mid": {k: len(v) for k, v in per_mid.items()},
        "ms_hop1": ms1,
        "ms_hop2": round(ms2_total, 2),
        "ms_total": round(ms1 + ms2_total, 2),
        # 组合链成品证据数：1 条概述 + 每个中间实体 1 条
        "evidence_items": 1 + len(per_mid),
        "mids": mids[:TOP_N],
        "sample": distinct[:4],
    }


def probe_via_adapter(adapter, name: str) -> dict:
    """按真实适配器路径跑「疾病→药→（反查）病」，含实体解析与模板选择开销。"""
    subject = HealthEntity(name, EntityType.DISEASE)
    started = time.perf_counter()
    first = adapter.query(Intent(QueryType.DISEASE_DRUGS, subject), limit=HOP1_LIMIT)
    hop1_ms = (time.perf_counter() - started) * 1000.0

    root = str(subject.name).strip()
    drugs = [e.content for e in first][:TOP_N]
    started = time.perf_counter()
    second: list = []
    for drug in drugs:
        second.extend(
            adapter.query(
                Intent(QueryType.DRUG_DISEASES, HealthEntity(drug, EntityType.DRUG)),
                limit=PER_MID,
            )
        )
    hop2_ms = (time.perf_counter() - started) * 1000.0

    # 关键核对：第二跳证据的 metadata["entity"] 是谁？决定 reliability 会不会误判
    meta_entity = ""
    if second:
        meta_entity = str(dict(second[0].metadata or {}).get("entity") or "")
    # 同批证据是否共享同一个 metadata 对象（决定能否原地改）
    shared = len(second) >= 2 and second[0].metadata is second[-1].metadata
    return {
        "entity": name,
        "hop1": len(first),
        "hop2": len(second),
        "ms_hop1": round(hop1_ms, 2),
        "ms_hop2": round(hop2_ms, 2),
        "meta_entity": meta_entity,
        "meta_shared": shared,
        "root_leaked": any(e.content == root for e in second),
        "sample": [e.content for e in second[:4]],
    }


def main() -> int:
    client = Neo4jReadOnlyClient()
    if not client.ping():
        print("[FATAL] Neo4j unavailable; probe aborted (no write performed)")
        return 2

    print("=" * 92)
    print("READ-ONLY PROBE: 3 composition chains (MATCH only, zero write)")
    print(f"budget: hop1<={HOP1_LIMIT} (+1 probe)  TOP_N={TOP_N}  PER_MID={PER_MID}")
    print("=" * 92)

    cases = [
        ("Chain1 disease->drug->other-disease", _Q_DRUGS, _Q_DRUG_DISEASES,
         ("感冒", "高血压", "糖尿病")),
        ("Chain2 disease->complication->symptom", _Q_COMPLICATIONS, _Q_DISEASE_SYMPTOMS,
         ("高血压", "糖尿病", "感冒")),
        ("Chain3 symptom->disease->department", _Q_SYMPTOM_DISEASES, _Q_DISEASE_DEPARTMENT,
         ("头痛", "乏力", "失眠")),
    ]

    report: dict = {"generated_at": datetime.now().isoformat(timespec="seconds"), "chains": {}}
    for title, q1, q2, entities in cases:
        print(f"\n[{title}]")
        print(f"  {'entity':<8}{'hop1':>6}{'more':>6}{'hop2':>6}{'items':>7}{'ms1':>8}{'ms2':>8}  sample")
        results = []
        for name in entities:
            try:
                r = probe_chain(client, name, q1, q2)
            except Exception as exc:  # noqa: BLE001 - 探针不因单条失败中断
                print(f"  {name:<8} ERROR {type(exc).__name__}")
                continue
            results.append(r)
            ok = "[OK]" if (r["hop1"] and r["hop2_distinct"]) else "[--]"
            more = "Y" if r["hop1_has_more"] else "n"
            print(
                f"  {name:<8}{r['hop1']:>6}{more:>6}{r['hop2_distinct']:>6}"
                f"{r['evidence_items']:>7}{r['ms_hop1']:>8}{r['ms_hop2']:>8}  "
                f"{ok} {r['mids']} -> {r['sample']}"
            )
        report["chains"][title] = results

    print("\n[adapter path] disease->drug->disease (entity resolve + template select)")
    adapter = Neo4jKnowledgeGraphAdapter(client=client)
    adapter_rows = []
    for name in ("感冒", "高血压"):
        r = probe_via_adapter(adapter, name)
        adapter_rows.append(r)
        print(
            f"  {name}: hop1={r['hop1']} hop2={r['hop2']} "
            f"ms1={r['ms_hop1']} ms2={r['ms_hop2']} total={round(r['ms_hop1'] + r['ms_hop2'], 2)}ms"
        )
        print(f"    metadata['entity'] = {r['meta_entity']!r}  shared_dict={r['meta_shared']}")
        print(f"    root leaked into hop2: {r['root_leaked']}   sample={r['sample']}")
    report["adapter"] = adapter_rows

    # 落 runtime/：本仓 eval/、audit/、scripts/ 在受限令牌下不可写，
    # runtime/ 是既定的运行期数据目录（会话库也在这里），且不进 git。
    out_dir = _ROOT / "runtime" / "probe_reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"chain_probe_{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n" + "=" * 92)
    print(f"report written: {out_path.relative_to(_ROOT)}")
    print("note: read-only; no write, no code change, no LLM / vector store call")
    print("=" * 92)
    client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

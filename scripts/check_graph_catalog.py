"""只读自检：线上图谱 schema 是否仍与 ``domain.relations`` 目录一致。

为什么需要它：关系语义已经收敛到一处（目录），但**目录与库**之间仍可能漂移——
改名、改方向、某条关系整段消失，都会让「某个面永远查不到」悄悄复发。
本脚本把这种漂移变成一次可执行的检查（CI 或发版前跑）。

用法（只读，不写库）：
    py -3.12 scripts/check_graph_catalog.py
    py -3.12 scripts/check_graph_catalog.py --verbose

退出码：
    0  目录与库一致
    1  存在漂移（缺关系 / 多关系 / 方向不符）
    2  无法连接图谱（跳过，不当成失败）
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contexts.medical_qa.domain.relations import QUALITY_DATA_GAP, RELATION_CATALOG  # noqa: E402
from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient  # noqa: E402

#: 关系 → (起点标签, 终点标签, 条数)。labels()[0] 足够：库内不存在多标签节点组。
_SCHEMA_CYPHER = (
    "MATCH (a)-[r]->(b) "
    "RETURN type(r) AS rel, labels(a)[0] AS from_label, labels(b)[0] AS to_label, "
    "count(*) AS count"
)

#: 数据缺口自检：两端同名的边有多少（drugs_of 的病灶，修数据后应显著下降）
_SELF_REFERENCE_CYPHER = (
    "MATCH (a)-[r:drugs_of]->(b) WHERE a.name = b.name RETURN count(*) AS count"
)

#: 科室双通道名称空间核对：属性口径（分诊用）与节点口径（图谱结构）是否同名
_DEPT_PROPERTY_CYPHER = (
    "MATCH (d:Disease) UNWIND d.cure_department AS x "
    "WITH DISTINCT trim(toString(x)) AS name WHERE name <> '' RETURN name"
)
_DEPT_NODE_CYPHER = "MATCH (p:Department) RETURN DISTINCT p.name AS name"


def department_name_diff(client: Neo4jReadOnlyClient) -> int:
    """打印两套科室名称的差集；返回差集总数（0 表示可以安全并集/去重）。"""
    try:
        property_names = {
            str(row.get("name") or "").strip()
            for row in client.query(_DEPT_PROPERTY_CYPHER) or []
        }
        node_names = {
            str(row.get("name") or "").strip()
            for row in client.query(_DEPT_NODE_CYPHER) or []
        }
    except Exception as exc:
        print(f"[SKIP] 科室名称核对失败：{type(exc).__name__}")
        return -1

    property_names.discard("")
    node_names.discard("")
    only_property = sorted(property_names - node_names)
    only_node = sorted(node_names - property_names)
    print(
        f"科室名称：属性 {len(property_names)} 个 / 节点 {len(node_names)} 个 / "
        f"交集 {len(property_names & node_names)} 个"
    )
    if only_property:
        print(f"  仅属性有（无对应节点，反向查询取不到）：{only_property}")
    if only_node:
        print(f"  仅节点有（正向需靠 belongs_to 补）：{only_node}")
    if not only_property and not only_node:
        print("  [OK] 两套名称完全一致，可直接并集去重")
    return len(only_property) + len(only_node)


def _fmt(rows: list[dict]) -> dict[str, tuple[str, str, int]]:
    table: dict[str, tuple[str, str, int]] = {}
    for row in rows:
        rel = str(row.get("rel") or "")
        if not rel:
            continue
        table[rel] = (
            str(row.get("from_label") or ""),
            str(row.get("to_label") or ""),
            int(row.get("count") or 0),
        )
    return table


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="比对图谱 schema 与关系目录（只读）")
    parser.add_argument("--verbose", action="store_true", help="打印每条关系与条数")
    parser.add_argument(
        "--department-diff", action="store_true",
        help="额外核对 cure_department 属性值与 Department 节点名的差集",
    )
    args = parser.parse_args(argv)

    client = Neo4jReadOnlyClient()
    try:
        try:
            rows = client.query(_SCHEMA_CYPHER)
        except Exception as exc:  # 连接/鉴权失败 → 跳过，不判失败
            print(f"[SKIP] 无法连接图谱，跳过漂移自检：{type(exc).__name__}")
            return 2

        online = _fmt(rows)
        problems: list[str] = []

        missing = sorted(set(RELATION_CATALOG) - set(online))
        extra = sorted(set(online) - set(RELATION_CATALOG))
        if missing:
            problems.append(f"库内缺少关系：{missing}")
        if extra:
            problems.append(f"库内多出未登记关系：{extra}")

        for rel, spec in RELATION_CATALOG.items():
            if rel not in online:
                continue
            from_label, to_label, count = online[rel]
            if (from_label, to_label) != (spec.from_label, spec.to_label):
                problems.append(
                    f"{rel} 方向不符：库内 {from_label}->{to_label}，"
                    f"目录 {spec.from_label}->{spec.to_label}"
                )
            if args.verbose:
                flag = "（数据缺口）" if spec.quality == QUALITY_DATA_GAP else ""
                print(f"  {rel:<14} {from_label}->{to_label:<10} {count:>7} 条{flag}")
            if spec.quality == QUALITY_DATA_GAP and count == 0:
                print(f"[NOTE] {rel} 已无数据，可考虑从数据缺口清单移除")

        try:
            for row in client.query(_SELF_REFERENCE_CYPHER) or []:
                self_ref = int(row.get("count") or 0)
                if self_ref:
                    print(f"[NOTE] drugs_of 两端同名的边仍有 {self_ref} 条（数据缺口未修复）")
        except Exception:  # 自检附加项，失败不影响结论
            pass

        if args.department_diff:
            department_name_diff(client)

        if problems:
            print("[DRIFT]")
            for item in problems:
                print(f"  - {item}")
            return 1

        print(f"[OK] 目录与图谱一致：{len(RELATION_CATALOG)} 条关系、方向全部匹配")
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())

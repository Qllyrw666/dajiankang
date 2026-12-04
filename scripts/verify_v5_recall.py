"""v5 验收脚本：真实图谱上验证「症状 → Top3 疾病」硬指标。

用法（需要 Neo4j 可连通；只读）：
    py -3.12 scripts/verify_v5_recall.py
    py -3.12 scripts/verify_v5_recall.py --symptom 发热 --expect 感冒

退出码：
    0  Top3 包含期望疾病（默认"感冒"）
    1  未包含
    2  未启用子图能力或图谱无证据（配置/数据问题）
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contexts.medical_qa.composition import build_dependencies  # noqa: E402
from contexts.medical_qa.domain.enums import EntityType  # noqa: E402
from contexts.medical_qa.domain.value_objects import HealthEntity  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="验证症状→疾病子图召回")
    parser.add_argument("--symptom", default="发热", help="症状名（图谱标准名）")
    parser.add_argument("--expect", default="感冒", help="期望出现在 Top3 的疾病名")
    parser.add_argument("--limit", type=int, default=40)
    args = parser.parse_args(argv)

    deps = build_dependencies()
    try:
        if deps.kg_subgraph is None:
            print("[FAIL] 未启用子图能力（enable_subgraph=False 或组合根未注入）")
            return 2
        # 走真实实体解析：用户说"发热"、图谱叫"发烧"时也要先对齐
        hints = deps.entity_hints.resolve(args.symptom)
        entity = hints[0] if hints else HealthEntity(args.symptom, EntityType.SYMPTOM)
        print(f"实体对齐：{args.symptom} -> {entity.name}（{entity.type.value}）")
        evidences = deps.kg_subgraph.query_subgraph(
            entities=[entity],
            facets=("symptoms", "definition"),
            hops=2,
            limit=args.limit,
        )
        if not evidences:
            print("[FAIL] 图谱未返回任何证据（症状名可能不在库中）")
            return 2

        print(f"症状：{args.symptom}　证据条数：{len(evidences)}")
        for item in evidences[:12]:
            print(f"  - {item.content}")

        # hop=1 的"可能相关疾病"即 Top3 排名结果
        ranked = [
            item.content.split(" ")[-1]
            for item in evidences
            if item.metadata.get("relation") == "has_symptom"
            and item.metadata.get("hop") == 1
        ]
        top3 = ranked[:3]
        print(f"Top3：{top3}")
        if args.expect in top3:
            print(f"[PASS] {args.expect} 进入 Top3")
            return 0
        print(f"[FAIL] {args.expect} 未进入 Top3")
        return 1
    finally:
        deps.close()


if __name__ == "__main__":
    sys.exit(main())

"""挑选真实实体（临时探查脚本，只读）。"""

from __future__ import annotations

import json

from common import neo4j_client, utf8_stdout

utf8_stdout()
c = neo4j_client()
q = c.query

print("--- 候选常见病是否存在 ---")
for n in ["感冒", "高血压", "糖尿病", "肺炎", "冠心病", "胃炎", "支气管炎", "咽炎",
          "贫血", "便秘", "头痛", "发烧", "发热", "腹泻", "失眠"]:
    rows = q(
        "MATCH (n) WHERE n.name = $name "
        "RETURN labels(n) AS labels, size([(n)--()|1]) AS degree",
        {"name": n},
    )
    print(n, rows)

print("--- 关系最丰富的 Disease top 12 ---")
print(json.dumps(q(
    "MATCH (d:Disease) OPTIONAL MATCH (d)-[r]->() WITH d, count(r) AS deg "
    "WHERE deg > 0 RETURN d.name AS name, deg ORDER BY deg DESC LIMIT 12"
), ensure_ascii=False))

print("--- 感冒的九类关系实际取值 ---")
for rel, label in [("has_symptom", "Symptom"), ("acompany_with", "Disease"),
                   ("command_drug", "Drug"), ("recommand_drug", "Drug"),
                   ("do_eat", "Food"), ("recommand_eat", "Food"), ("no_eat", "Food"),
                   ("need_check", "Check"), ("belongs_to", "Department")]:
    rows = q(
        f"MATCH (d:Disease {{name: $name}})-[:{rel}]->(x:{label}) "
        "RETURN DISTINCT x.name AS name LIMIT 8",
        {"name": "感冒"},
    )
    print(rel, [r["name"] for r in rows])

print("--- 高频症状（入度 top 15）---")
print(json.dumps(q(
    "MATCH (d:Disease)-[:has_symptom]->(s:Symptom) "
    "RETURN s.name AS name, count(DISTINCT d) AS c ORDER BY c DESC LIMIT 15"
), ensure_ascii=False))

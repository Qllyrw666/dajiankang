"""二次探查：为用例矩阵挑选有数据支撑的真实实体（只读）。"""

from __future__ import annotations

import json

from common import neo4j_client, utf8_stdout

utf8_stdout()
c = neo4j_client()
q = c.query

NAMES = [
    "感冒", "高血压", "糖尿病", "肺炎", "冠心病", "胃炎", "支气管炎", "咽炎",
    "原发性高血压", "脂肪肝", "功能性消化不良", "失眠", "便秘", "头痛", "腹泻",
    "发烧", "咽痛", "腹痛", "恶心", "乏力", "呼吸困难", "鼻塞", "流鼻涕", "低热", "咳嗽",
    "感冒灵颗粒", "利巴韦林颗粒", "银芩胶囊", "穿心莲片", "阿奇霉素片", "氯雷他定片",
    "盐酸二甲双胍片", "布洛芬缓释胶囊",
    "芝麻", "鹌鹑蛋", "鸡蛋", "赤小豆粥", "葱蒜粥", "咸鱼", "油条", "白酒", "螃蟹",
    "血常规", "尿常规", "肺和胸膜听诊", "内科检查", "白细胞计数（WBC）",
    "酒精性脑损伤", "肝癌", "脑卒中", "湄公血吸虫病", "量子纠缠综合征", "TACE",
]

print("--- 名称 → 标签/度数 ---")
rows = q(
    "MATCH (n) WHERE n.name IN $names "
    "RETURN n.name AS name, labels(n) AS labels, size([(n)--()|1]) AS degree "
    "ORDER BY name",
    {"names": NAMES},
)
seen = {}
for r in rows:
    seen.setdefault(r["name"], []).append((r["labels"], r["degree"]))
for n in NAMES:
    print(f"{n}: {seen.get(n, '不存在')}")

print("--- 候选疾病的关系覆盖 ---")
for d in ["感冒", "高血压", "糖尿病", "肺炎", "冠心病", "胃炎", "支气管炎", "咽炎",
          "原发性高血压", "脂肪肝", "功能性消化不良"]:
    row = q(
        "MATCH (d:Disease {name: $name}) "
        "RETURN size([(d)-[:has_symptom]->(:Symptom)|1]) AS symptom, "
        "       size([(d)-[:acompany_with]->(:Disease)|1]) AS complication, "
        "       size([(d)-[:command_drug]->(:Drug)|1]) AS command_drug, "
        "       size([(d)-[:recommand_drug]->(:Drug)|1]) AS recommand_drug, "
        "       size([(d)-[:do_eat]->(:Food)|1]) AS do_eat, "
        "       size([(d)-[:recommand_eat]->(:Food)|1]) AS recommand_eat, "
        "       size([(d)-[:no_eat]->(:Food)|1]) AS no_eat, "
        "       size([(d)-[:need_check]->(:Check)|1]) AS need_check, "
        "       size([(d)-[:belongs_to]->(:Department)|1]) AS belongs_to, "
        "       d.desc IS NOT NULL AS has_desc, d.cause IS NOT NULL AS has_cause, "
        "       d.prevent IS NOT NULL AS has_prevent, d.cure_way IS NOT NULL AS has_cure_way, "
        "       d.cure_lasttime IS NOT NULL AS has_lasttime, d.cure_prob IS NOT NULL AS has_prob, "
        "       d.easy_get IS NOT NULL AS has_easy_get, d.cure_department AS dept",
        {"name": d},
    )
    print(d, json.dumps(row, ensure_ascii=False))

print("--- 症状 → 疾病候选数（前 3）---")
for s in ["发烧", "咽痛", "腹痛", "咳嗽"]:
    rows = q(
        "MATCH (d:Disease)-[:has_symptom]->(:Symptom {name: $name}) "
        "RETURN d.name AS disease LIMIT 5",
        {"name": s},
    )
    print(s, [r["disease"] for r in rows])

print("--- 药品 → 疾病 ---")
for g in ["感冒灵颗粒", "阿奇霉素片", "盐酸二甲双胍片"]:
    rows = q(
        "MATCH (d:Disease)-[:command_drug|recommand_drug]->(:Drug {name: $name}) "
        "RETURN d.name AS disease LIMIT 5",
        {"name": g},
    )
    print(g, [r["disease"] for r in rows])

print("--- 检查 → 疾病 ---")
for k in ["血常规", "肺和胸膜听诊"]:
    rows = q(
        "MATCH (d:Disease)-[:need_check]->(:Check {name: $name}) "
        "RETURN d.name AS disease LIMIT 5",
        {"name": k},
    )
    print(k, [r["disease"] for r in rows])

print("--- 食品 → 疾病（限制/推荐）---")
for f in ["咸鱼", "芝麻", "油条"]:
    rows = q(
        "MATCH (d:Disease)-[r:no_eat|do_eat|recommand_eat]->(:Food {name: $name}) "
        "RETURN d.name AS disease, type(r) AS rel LIMIT 6",
        {"name": f},
    )
    print(f, rows)

print("--- 疾病属性样例（感冒/高血压）---")
rows = q(
    "MATCH (d:Disease) WHERE d.name IN $names "
    "RETURN d.name AS name, left(d.desc, 60) AS desc, left(d.cause, 40) AS cause, "
    "       left(d.prevent, 40) AS prevent, toString(d.cure_way) AS cure_way, "
    "       d.cure_lasttime AS lasttime, d.cure_prob AS prob, left(d.easy_get, 30) AS easy_get, "
    "       d.cure_department AS dept",
    {"names": ["感冒", "高血压", "糖尿病", "肺炎"]},
)
print(json.dumps(rows, ensure_ascii=False, indent=1))

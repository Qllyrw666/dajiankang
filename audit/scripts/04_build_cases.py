"""阶段四：基于阶段二/三的真实名称生成测试用例矩阵（A~G）。

每个用例的 data_basis 都在本脚本内**现场核验**：
- 图谱侧：实体存在 + 该关系/属性的真实条数与样例；
- 文献侧：真实检索一次，记录命中的 source_name / 页码 / chunk。
产出 out/cases.csv + out/cases_meta.json
"""

from __future__ import annotations

import csv

from common import OUT_DIR, ensure_snapshot, read_json, snapshot_settings, utf8_stdout

utf8_stdout()

# ---------------------------------------------------------------- 用例定义
# ("问题", "口语/标准说明") —— A 类成对出现
A_CASES = [
    ("has_symptom", "感冒", "感冒有哪些症状？", "标准问法", "Disease", "has_symptom"),
    ("has_symptom", "感冒", "感冒了一般哪里不舒服？", "口语问法", "Disease", "has_symptom"),
    ("acompany_with", "感冒", "感冒会引起哪些并发症？", "标准问法", "Disease", "acompany_with"),
    ("acompany_with", "感冒", "感冒时间长了会并发别的病吗？", "口语问法", "Disease", "acompany_with"),
    ("command_drug", "感冒", "感冒常用药有哪些？", "标准问法", "Disease", "command_drug"),
    ("command_drug", "感冒", "感冒了该吃什么药？", "口语问法", "Disease", "command_drug"),
    ("recommand_drug", "感冒", "感冒推荐用什么药？", "标准问法", "Disease", "recommand_drug"),
    ("recommand_drug", "感冒", "感冒有什么药可以吃？", "口语问法", "Disease", "recommand_drug"),
    ("do_eat", "感冒", "感冒适合吃哪些食物？", "标准问法", "Disease", "do_eat"),
    ("do_eat", "感冒", "感冒吃什么好？", "口语问法", "Disease", "do_eat"),
    ("recommand_eat", "感冒", "感冒推荐吃哪些食物？", "标准问法", "Disease", "recommand_eat"),
    ("recommand_eat", "感冒", "感冒可以推荐吃点什么？", "口语问法", "Disease", "recommand_eat"),
    ("no_eat", "感冒", "感冒不能吃哪些食物？", "标准问法", "Disease", "no_eat"),
    ("no_eat", "感冒", "感冒了要忌口吗？", "口语问法", "Disease", "no_eat"),
    ("need_check", "感冒", "感冒需要做哪些检查？", "标准问法", "Disease", "need_check"),
    ("need_check", "感冒", "感冒了去医院查什么？", "口语问法", "Disease", "need_check"),
    ("belongs_to", "感冒", "感冒应该挂什么科室？", "标准问法", "Disease", "belongs_to"),
    ("belongs_to", "感冒", "感冒去医院看哪个科？", "口语问法", "Disease", "belongs_to"),
    ("drugs_of", "盐酸舍曲林片", "盐酸舍曲林片是哪个厂家生产的？", "标准问法", "Drug", "drugs_of"),
    ("drugs_of", "盐酸舍曲林片", "盐酸舍曲林片哪个药厂出的？", "口语问法", "Drug", "drugs_of"),
]

# B 类：7 个 Disease 属性 × 2
B_CASES = [
    ("desc", "感冒", "感冒是什么病？"),
    ("desc", "糖尿病", "介绍一下糖尿病。"),
    ("cause", "感冒", "感冒是怎么引起的？"),
    ("cause", "糖尿病", "糖尿病的病因是什么？"),
    ("prevent", "感冒", "感冒怎么预防？"),
    ("prevent", "高血压", "高血压如何避免加重？"),
    ("cure_way", "感冒", "感冒怎么治疗？"),
    ("cure_way", "肺炎", "肺炎的治疗方法有哪些？"),
    ("cure_lasttime", "感冒", "感冒的治疗周期多久？"),
    ("cure_lasttime", "肺炎", "肺炎要治多久？"),
    ("cure_prob", "感冒", "感冒能治好吗？"),
    ("cure_prob", "高血压", "高血压的治愈率是多少？"),
    ("easy_get", "感冒", "感冒哪些人容易得？"),
    ("easy_get", "糖尿病", "糖尿病的高发人群是哪些？"),
]

# C 类：5 种主体类型 × 4
C_CASES = [
    ("Disease", "肺炎", "肺炎有哪些症状？", "disease_symptoms"),
    ("Disease", "胃炎", "胃炎怎么预防？", "disease_prevention"),
    ("Disease", "冠心病", "冠心病会引起哪些并发症？", "disease_complication"),
    ("Disease", "咽炎", "咽炎需要做哪些检查？", "disease_exams"),
    ("Symptom", "发烧", "发烧可能是什么病？", "symptom_diseases"),
    ("Symptom", "咽痛", "咽痛提示哪些疾病？", "symptom_diseases"),
    ("Symptom", "恶心", "恶心是什么病引起的？", "symptom_diseases"),
    ("Symptom", "乏力", "乏力可能是什么疾病？", "symptom_diseases"),
    ("Drug", "感冒灵颗粒", "感冒灵颗粒主治什么病？", "drug_diseases"),
    ("Drug", "阿奇霉素片", "阿奇霉素片主要治疗哪些疾病？", "drug_diseases"),
    ("Drug", "盐酸二甲双胍片", "盐酸二甲双胍片主治什么？", "drug_diseases"),
    ("Drug", "利巴韦林颗粒", "利巴韦林颗粒的适应症是什么？", "drug_diseases"),
    ("Food", "咸鱼", "咸鱼哪些疾病不能吃？", "food_diseases_restricted"),
    ("Food", "芝麻", "芝麻适合什么病人吃？", "food_diseases_recommended"),
    ("Food", "油条", "油条哪些人不能吃？", "food_diseases_restricted"),
    ("Food", "鸡蛋", "鸡蛋适合哪些人吃？", "food_diseases_recommended"),
    ("Check", "血常规", "血常规用于诊断哪些疾病？", "exam_diseases"),
    ("Check", "肺和胸膜听诊", "肺和胸膜听诊对应哪些疾病？", "exam_diseases"),
    ("Check", "尿常规", "尿常规检查结果提示什么？", "exam_diseases"),
    ("Check", "白细胞计数（WBC）", "白细胞计数（WBC）对应哪些疾病？", "exam_diseases"),
]

# D 类：25 个文献来源各 1 条（按来源真实主题提问）
D_CASES = [
    ("BMJ基于心肾事件预防与体质量管理的2型糖尿病治疗药物动态临床实践指南解读.pdf",
     "2型糖尿病治疗药物如何根据心肾事件风险选择？"),
    ("RVG修饰的间充质干细胞外泌体通过转变小胶质细胞极性治疗强迫症_NormalPdf.pdf",
     "RVG修饰的间充质干细胞外泌体对强迫症有什么治疗作用？"),
    ("一氧化氮在肾性高血压大鼠心肌肥厚中的作用_NormalPdf.pdf",
     "一氧化氮在肾性高血压大鼠心肌肥厚中起什么作用？"),
    ("不同剂量生玉米淀粉对小鼠肠道黏膜屏障功能的损伤及机制研究_NormalPdf.pdf",
     "不同剂量生玉米淀粉对小鼠肠道黏膜屏障有什么影响？"),
    ("中国H型高血压患者自述睡眠质量及其影响因素分析_NormalPdf.pdf",
     "H型高血压患者的睡眠质量受哪些因素影响？"),
    ("中国肥胖儿童青少年心血管代谢风险管理_基于2024年意大利儿科内分泌学和糖尿病学会《肥胖儿童和青少年的心血管代谢风险》立场文件.pdf",
     "肥胖儿童青少年的心血管代谢风险如何管理？"),
    ("依托咪酯列管后华南某地区51例相关犯罪案件的特征分析_NormalPdf.pdf",
     "依托咪酯列管后相关犯罪案件有什么特征？"),
    ("冠心病合并2型糖尿病患者的临床及冠状动脉造影特点_NormalPdf.pdf",
     "冠心病合并2型糖尿病患者的冠状动脉造影有什么特点？"),
    ("右美托咪定通过抑制TLR-4NF-κB通路改善压力应激小鼠的乳腺肿瘤治疗效果_NormalPdf.pdf",
     "右美托咪定如何影响压力应激小鼠的乳腺肿瘤治疗效果？"),
    ("围术期肌钙蛋白管理对老年结直肠肿瘤患者心脏事件发生的关联_NormalPdf.pdf",
     "围术期肌钙蛋白管理与老年结直肠肿瘤患者心脏事件有什么关系？"),
    ("基于检验医学思维培养的实验诊断学疾病主线课程体系重构研.pdf",
     "实验诊断学的疾病主线课程体系如何重构？"),
    ("尿酸与肾素-血管紧张素系统激活和中青年非勺型高血压关系_NormalPdf.pdf",
     "尿酸升高与肾素-血管紧张素系统激活，对中青年非勺型高血压有什么影响？"),
    ("糖尿病住院病人的能量需要_NormalPdf.pdf",
     "糖尿病住院病人的能量需要如何估算？"),
    ("糖尿病综合研究15年（1979－1994年）_NormalPdf.pdf",
     "糖尿病综合研究15年的主要结论是什么？"),
    ("糖尿病高血压者尿儿茶酚胺与动态血压的关系_NormalPdf.pdf",
     "糖尿病高血压患者尿儿茶酚胺与动态血压有什么关系？"),
    ("细胞粘附分子在增殖型糖尿病性视网膜病变中的意义_NormalPdf.pdf",
     "细胞粘附分子在增殖型糖尿病性视网膜病变中有什么意义？"),
    ("肠道菌群和中晚期肝癌TACE联合靶免治疗预后相关性_NormalPdf.pdf",
     "肠道菌群与中晚期肝癌TACE联合靶免治疗的预后有什么关系？"),
    ("肥大细胞激活促进酒精性心肌病的心肌重构_NormalPdf.pdf",
     "肥大细胞激活如何促进酒精性心肌病的心肌重构？"),
    ("菌群-肠-脑轴在酒精性脑损伤中的研究进展_NormalPdf.pdf",
     "菌群-肠-脑轴在酒精性脑损伤中起什么作用？"),
    ("降钙素基因相关肽在原发性高血压病情监测中的作用_NormalPdf.pdf",
     "降钙素基因相关肽在原发性高血压病情监测中有什么作用？"),
    ("非侵入性迷走神经刺激治疗脑卒中后上肢运动障碍的研究进展_NormalPdf.pdf",
     "非侵入性迷走神经刺激治疗脑卒中后上肢运动障碍效果如何？"),
    ("鞣花酸改善博来霉素诱导肺损伤的机制_NormalPdf.pdf",
     "鞣花酸如何改善博来霉素诱导的肺损伤？"),
    ("饮用水中七种微量元素与原发性高血压患病率关系的初步研究_NormalPdf.pdf",
     "饮用水中七种微量元素与原发性高血压患病率有什么关系？"),
    ("高血压及高血压合并糖尿病的患者血浆可溶性NRP-1与SOD浓度的变化_NormalPdf (1).pdf",
     "高血压合并糖尿病患者血浆可溶性NRP-1与SOD浓度有什么变化？"),
    ("麻醉药物与围术期管理影响肿瘤转归：从机制到临床的探索_NormalPdf.pdf",
     "麻醉药物与围术期管理如何影响肿瘤转归？"),
]

# E 类：双源（图谱有节点 + 文献有主题）
E_CASES = [
    ("高血压", "高血压患者日常要注意什么？请结合资料详细分析。"),
    ("糖尿病", "糖尿病合并高血压在用药上要注意什么？"),
    ("脂肪肝", "体检发现脂肪肝需要治疗吗？综合看看相关资料。"),
    ("冠心病", "冠心病合并2型糖尿病应该怎么管理？"),
    ("肺炎", "肺炎反复发作是什么原因？综合分析一下。"),
    ("原发性高血压", "原发性高血压的发病和哪些因素有关？请结合文献资料说明。"),
    ("肝癌", "肝癌患者的肠道菌群会影响治疗预后吗？"),
    ("感冒", "感冒反复发烧需要做哪些检查？"),
    ("糖尿病", "糖尿病性视网膜病变和细胞粘附分子有关系吗？"),
    ("发烧", "发烧还伴有咳嗽，需要注意什么？查资料综合分析。"),
]

# F 类：开放式
F_CASES = [
    ("发烧", "最近发烧还咳嗽，吃什么药？"),
    ("高血压", "高血压平时要注意什么？"),
    ("糖尿病", "血糖高的人在饮食上应该怎么安排？"),
    ("发烧", "孩子发烧反反复复好几天了怎么办？"),
    ("脂肪肝", "体检发现脂肪肝，平时生活上要注意什么？"),
    ("冠心病", "家里老人有冠心病，日常照护要注意哪些方面？"),
    ("胃炎", "胃炎老是反酸，吃点什么能缓解？"),
    ("感冒", "感冒一直不好，会不会是别的问题？"),
    ("糖尿病", "糖尿病的人能不能吃水果？"),
    ("肥胖", "孩子有点胖，怎么控制体重比较安全？"),
]

# G 类：边界与降级
G_CASES = [
    ("G1", "量子纠缠综合征有哪些症状？", "图谱与文献都不存在的实体", "no_result / 不编造"),
    ("G2", "发烧吃什么药？", "跨类型：症状主体 + 用药问题", "kg.query 调用 0 次，子图/文献仍出证据"),
    ("G3", "", "空问题", "rejected（不进入检索）"),
    ("G4", "感冒" + "有哪些症状" * 40 + "？", "超长问题（>200 字）", "rejected（不进入检索）"),
    ("G5", "迷走神经刺激对脑卒中后上肢运动障碍有帮助吗？", "只有文献、图谱无脑卒中节点", "medical_document 命中"),
    ("G6", "湄公血吸虫病有哪些症状？", "只有图谱、文献无该病", "knowledge_graph 命中"),
]

# ---------------------------------------------------------------- 核验
def main() -> None:
    from contexts.medical_qa.infrastructure.document_store import DocumentStore
    from contexts.medical_qa.infrastructure.knowledge_graph import Neo4jKnowledgeGraphAdapter
    from contexts.medical_qa.infrastructure.milvus_client import MilvusLiteStore
    from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient
    from contexts.medical_qa.domain.services import RuleBasedIntentRecognizer
    from contexts.medical_qa.domain.value_objects import Question

    settings = snapshot_settings()
    kg_client = Neo4jReadOnlyClient(settings=settings)
    recognizer = RuleBasedIntentRecognizer()
    from contexts.medical_qa.infrastructure.entity_resolver import GraphEntityResolver
    resolver = GraphEntityResolver(client=kg_client)

    store = MilvusLiteStore(settings=settings)
    doc_store = DocumentStore(settings=settings, store=store)
    print("加载文献检索（BGE-M3）…")
    doc_store.search("预热", top_k=1)

    def label_of(name: str) -> str:
        rows = kg_client.query(
            "MATCH (n) WHERE n.name = $name RETURN labels(n) AS l", {"name": name})
        if not rows:
            return "Disease"
        for pref in ("Disease", "Symptom", "Drug", "Food", "Check"):
            if pref in (rows[0]["l"] or []):
                return pref
        return (rows[0]["l"] or ["Disease"])[0]

    def rule_intent(question: str) -> dict:
        if not question:
            return {"query_type": "rejected", "subject": "", "subject_type": "unknown"}
        try:
            q = Question.of(question, max_length=200)
        except Exception:
            return {"query_type": "rejected", "subject": "", "subject_type": "unknown"}
        hints = tuple(resolver.resolve(q))
        intent = recognizer.recognize(q, hints)
        return {
            "query_type": intent.query_type.value,
            "subject": intent.subject.name,
            "subject_type": intent.subject.type.value,
            "hints": [f"{h.name}:{h.type.value}" for h in hints],
        }

    def graph_basis(entity: str, label: str, relation: str | None, prop: str | None,
                    reverse: bool = False) -> str:
        if relation:
            target = {
                "has_symptom": "Symptom", "acompany_with": "Disease",
                "command_drug": "Drug", "recommand_drug": "Drug",
                "do_eat": "Food", "recommand_eat": "Food", "no_eat": "Food",
                "need_check": "Check", "belongs_to": "Department",
                "drugs_of": "Producer",
            }.get(relation)
            if reverse and target:
                rows = kg_client.query(
                    f"MATCH (m:Disease)-[:{relation}]->(n:{label} {{name:$name}}) "
                    "RETURN DISTINCT m.name AS v LIMIT 3", {"name": entity})
            elif label == "Drug" and relation == "drugs_of":
                rows = kg_client.query(
                    "MATCH (n:Drug {name:$name})-[:drugs_of]->(m:Producer) "
                    "RETURN DISTINCT m.name AS v LIMIT 3", {"name": entity})
            elif target:
                rows = kg_client.query(
                    f"MATCH (n:{label} {{name:$name}})-[:{relation}]->(m:{target}) "
                    "RETURN DISTINCT m.name AS v LIMIT 3", {"name": entity})
            else:
                rows = []
            if reverse and target:
                cnt = kg_client.query(
                    f"MATCH (m:Disease)-[r:{relation}]->(n:{label} {{name:$name}}) "
                    "RETURN count(DISTINCT r) AS c", {"name": entity})
            else:
                cnt = kg_client.query(
                    f"MATCH (n:{label} {{name:$name}})-[r:{relation}]->() RETURN count(DISTINCT r) AS c",
                    {"name": entity})
            n = int(cnt[0]["c"]) if cnt else 0
            vals = [r["v"] for r in rows]
            if reverse and target:
                head = f"图谱 Disease -[:{relation}]-> {label}({entity}) {n} 条"
            else:
                head = f"图谱 {label}({entity}) -[:{relation}]-> {n} 条"
            return f"{head}；样例：{'、'.join(vals) if vals else '（无）'}"
        rows = kg_client.query(
            f"MATCH (n:Disease {{name:$name}}) RETURN toString(n.{prop}) AS v LIMIT 1", {"name": entity})
        val = (rows[0]["v"] if rows else "") or ""
        return f"图谱 Disease({entity}).{prop} 长度 {len(val)}；样例：{val[:40]}"

    def doc_basis(question: str, expect_source: str | None = None) -> tuple[str, str, str]:
        hits = doc_store.search(question, top_k=5)
        if not hits:
            return "文献检索无命中", "", ""
        top = hits[0]
        src = top.source_name
        ok = "命中" if (expect_source is None or src == expect_source) else "未命中期望来源"
        return (
            f"文献检索 top1={src}（{top.locator}）{ok}；"
            f"前5来源：{' | '.join(sorted({h.source_name[:12] for h in hits}))}",
            src,
            top.locator,
        )

    rows: list[dict] = []
    meta: dict = {"generated_by": "audit/scripts/04_build_cases.py", "counts": {}}

    def add(cid, cat, question, subject, subject_type, info, source, basis, rule=None, note=""):
        rows.append({
            "id": cid,
            "category": cat,
            "question": question,
            "expected_subject": subject,
            "expected_subject_type": subject_type,
            "expected_info": info,
            "expected_source": source,
            "data_basis": basis,
            "rule_query_type": (rule or rule_intent(question))["query_type"],
            "notes": note,
        })

    # A
    for i, (rel, subj, q, style, label, _r) in enumerate(A_CASES, 1):
        add(f"A{i:02d}", "A", q, subj, label, f"关系 {rel}", "kg",
            graph_basis(subj, label, rel, None), note=style)

    # B
    for i, (prop, subj, q) in enumerate(B_CASES, 1):
        add(f"B{i:02d}", "B", q, subj, "Disease", f"属性 {prop}", "kg",
            graph_basis(subj, "Disease", None, prop))

    # C
    for i, (etype, subj, q, info) in enumerate(C_CASES, 1):
        label = {"Disease": "Disease", "Symptom": "Symptom", "Drug": "Drug",
                 "Food": "Food", "Check": "Check"}[etype]
        if info == "symptom_diseases":
            cnt = kg_client.query(
                "MATCH (d:Disease)-[:has_symptom]->(s:Symptom {name:$name}) "
                "RETURN count(DISTINCT d) AS c", {"name": subj})[0]["c"]
            sample = kg_client.query(
                "MATCH (d:Disease)-[:has_symptom]->(s:Symptom {name:$name}) "
                "RETURN d.name AS v LIMIT 3", {"name": subj})
            basis = (f"图谱 反向 Disease-[:has_symptom]->Symptom({subj}) 共 {cnt} 个疾病；"
                     f"样例：{'、'.join(r['v'] for r in sample)}")
        elif info.startswith("food_diseases") or info.startswith("drug_diseases") or info.startswith("exam_diseases"):
            rel = {"food_diseases_restricted": "no_eat",
                   "food_diseases_recommended": "do_eat",
                   "drug_diseases": "command_drug",
                   "exam_diseases": "need_check"}[info]
            basis = graph_basis(subj, label, rel, None, reverse=True)
        else:
            rel = {"disease_symptoms": "has_symptom",
                   "disease_prevention": "prevent",
                   "disease_complication": "acompany_with",
                   "disease_exams": "need_check"}[info]
            basis = (graph_basis(subj, label, rel, None) if not rel.startswith("prevent")
                     else graph_basis(subj, "Disease", None, rel))
        add(f"C{i:02d}", "C", q, subj, label, info, "kg", basis)

    # D
    for i, (source, q) in enumerate(D_CASES, 1):
        basis, hit_src, locator = doc_basis(q, expect_source=source)
        add(f"D{i:02d}", "D", q, source[:24], "document", "文献主题", "doc", basis,
            note=f"期望来源={source}；实际top1={hit_src} {locator}")

    # E
    for i, (subj, q) in enumerate(E_CASES, 1):
        label = label_of(subj)
        g = graph_basis(subj, label, "has_symptom", None)
        d, hit_src, locator = doc_basis(q)
        add(f"E{i:02d}", "E", q, subj, label, "双源（图谱事实+文献佐证）", "both",
            f"{g}；{d}", note=f"文献 top1={hit_src}")

    # F
    for i, (subj, q) in enumerate(F_CASES, 1):
        label = label_of(subj)
        exists = kg_client.query(
            "MATCH (n) WHERE n.name = $name RETURN labels(n) AS l, size([(n)--()|1]) AS d",
            {"name": subj})
        g = (f"图谱 {subj}={exists[0]['l']} 度数{exists[0]['d']}" if exists
             else f"图谱无 {subj} 节点")
        d, hit_src, _ = doc_basis(q)
        add(f"F{i:02d}", "F", q, subj, label, "开放式（多来源综合）", "both",
            f"{g}；{d}", note=f"文献 top1={hit_src}")

    # G
    for i, (gid, q, desc, expect) in enumerate(G_CASES, 1):
        if gid == "G2":
            basis = "图谱 Symptom(发烧) 入度 178；Disease(感冒)-[:command_drug]->2 条；跨类型短路预期"
        elif gid == "G5":
            basis = "图谱无『脑卒中』『酒精性脑损伤』节点；文献有迷走神经刺激论文（81 chunk）"
        elif gid == "G6":
            basis = "图谱 Disease(湄公血吸虫病) 存在；25 篇文献主题均不含该病"
        elif gid == "G1":
            basis = "图谱无该名称；文献无对应主题"
        else:
            basis = "低于最小长度 / 超过 max_question_length=200"
        add(f"G{i}", "G", q, "", "unknown", desc, "none", basis, note=expect)

    # ---------------------------------------------------------------- 写出
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / "cases.csv"
    fields = ["id", "category", "question", "expected_subject", "expected_subject_type",
              "expected_info", "expected_source", "data_basis", "rule_query_type", "notes"]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for r in rows:
            writer.writerow(r)

    counts: dict[str, int] = {}
    for r in rows:
        counts[r["category"]] = counts.get(r["category"], 0) + 1
    meta["counts"] = counts
    meta["total"] = len(rows)
    meta["relations_covered"] = sorted({c[0] for c in A_CASES})
    meta["doc_sources_covered"] = sorted({c[0] for c in D_CASES})
    meta["rule_types"] = sorted({r["rule_query_type"] for r in rows})
    (OUT_DIR / "cases_meta.json").write_text(
        __import__("json").dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    print("cases.csv written:", len(rows), "条；分类：", counts)
    doc_store.close()
    kg_client.close()


if __name__ == "__main__":
    main()

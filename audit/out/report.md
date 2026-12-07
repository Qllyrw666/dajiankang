# 智能问答系统 · 问答链路多路召回验证报告

生成时间：2026-12-03 17:29:16　执行机：Windows / `py -3.12`　项目根：`D:\大健康`

> 本报告所有数字均来自 `audit/out/` 下的落盘数据；每条结论都附可复查的 Cypher / 接口字段 / chunk 定位。
> 全程只读：Neo4j 走 `Neo4jReadOnlyClient`（`READ_ACCESS`），Milvus 只查目录快照，未做任何写入。

## 0. 结论先行

- **多路召回骨架可用，但远未达标**：P0 六项中通过 2 项，未通过 ['P0-1', 'P0-2', 'P0-3', 'P0-4']。
- 图谱侧：10 种关系全部在库（27.4 万条边），18 类固定问答命中时 `kg.query` 稳定返回证据；但 `belongs_to`、`drugs_of` 两种关系**没有任何入口**，永远取不到。
- 文献侧：稠密 + BM25 + RRF 自检 3/3 通过；但**固定类意图只查图谱**，25 条文献用例里有 3 条根本没发起文献检索。
- 子图召回（开放式）实际生效：F 类 9/10 条有子图证据，G2「发烧吃什么药」`kg.query` 调用 0 次仍产出 40 条图谱证据，跨类型短路按设计工作。
- 数据质量：`发热`在库中**不存在**（只有同义症状 `发烧`）；`drugs_of` 的 Producer 名等于药品名；1 个文献来源（35 chunk）整篇乱码。
- 数据零变更：图谱 44112 节点 / 274066 关系前后一致；Milvus 目录指纹前后一致（6d266f706f5682a8…）。

## 1. 盘点摘要

| 维度 | 实测值 | 证据 |
|---|---|---|
| 图谱标签 | 7 类：Producer(17201)、Disease(8808)、Symptom(5998)、Food(4870)、Drug(3828)、Check(3353)、Department(54) | `MATCH (n) RETURN labels(n) AS l, count(*)` |
| 图谱节点 / 关系 | 44112 / 274066 | `MATCH (n)`、`MATCH ()-[r]->()` |
| 关系类型 | 10 种（必需 10 种全在，缺失 无） | `MATCH ()-[r]->() RETURN type(r)` |
| Disease 属性 | 9 个（含 cure_department），desc/prevent 非空率 99.99% / 99.58% | `MATCH (d:Disease) UNWIND keys(d)` + 逐属性统计 |
| 文献来源 / chunk | 25 / 1230 | `get_collection_stats().row_count` |
| chunk 长度 | min 40 / median 466.0 / max 500，超长 0 条 | 全量 1230 行长度统计 |
| manifest | kb_version `05a3b0726ef2866c`，文档 25 / chunk 1230 | 与 Milvus 行数一致：**True** |
| 数据质量（图谱） | 空名 0；占位符名 0；重名 1 组（Disease 胎膜早破）；单字名 18；孤立节点 16957（Producer 16950） | 见 `graph_inventory.md` §2.6 |
| 数据质量（文献） | 1 个来源整篇乱码（35 chunk，CJK 占比 0.0） | `vector_quality_extra.json` |

关键名称专项（2.4）：

| 名称 | 结论 | 证据 |
|---|---|---|
| 发热 | **不存在** | `MATCH (n) WHERE n.name IN ['发热','发烧','感冒']` 返回 2 行，无“发热” |
| 发烧 | Symptom，度数 178 | 同上；另 `CONTAINS '发烧'` 命中 6 个名称（含 Disease「小儿发烧」） |
| 感冒 | Disease，度数 56，9 类关系齐全 | 同上 + 关系抽样 |

> 这条差异直接决定了用例设计：所有“发热”类问法必须按“发烧”构造，否则会误判成实体缺失。

## 2. 用例矩阵覆盖率

用例总数 **105** 条（要求 ≥80）。

| 分类 | 含义 | 条数 | 覆盖内容 |
|---|---|---|---|
| A | 关系覆盖（10 关系 × 标准/口语） | 20 | has_symptom / acompany_with / command_drug / recommand_drug / do_eat / recommand_eat / no_eat / need_check / belongs_to / drugs_of |
| B | Disease 属性 7 项 × 2 | 14 | desc/cause/prevent/cure_way/cure_lasttime/cure_prob/easy_get |
| C | 主体类型 5 类 × 4 | 20 | Disease / Symptom / Drug / Food / Check |
| D | 文献来源逐篇 | 25 | 25 个 source 各 1 条 |
| E | 双源问题 | 10 | 图谱有节点 + 文献有主题 |
| F | 开放式问题 | 10 | 多来源综合 |
| G | 边界与降级 | 6 | 不存在实体/跨类型/空/超长/仅文献/仅图谱 |

实际覆盖到的关系：`has_symptom`、`acompany_with`、`command_drug`、`recommand_drug`、`do_eat`、`recommand_eat`、`no_eat`、`need_check`、`belongs_to`、`drugs_of`（10/10）。

实际覆盖到的文献来源：25 / 25（D 类逐篇覆盖）。

每条用例的 `data_basis` 都写明了具体节点名/关系条数/chunk 定位，见 `audit/out/cases.csv`。

## 3. 执行统计（阶段五）

| 指标 | 值 |
|---|---|
| 用例总数 / 总耗时 | 105 / 49.2s（单条均值 469ms） |
| status 分布 | {"ok": 101, "insufficient_evidence": 2, "rejected": 2} |
| sources 分布 | {"knowledge_graph": 51, "knowledge_graph+medical_document": 46, "medical_document": 6, "": 2} |
| reliability 分布 | {"supported": 101, "unsupported": 2, "unknown": 2} |
| query_type 分布 | {"disease_symptoms": 4, "open_question": 45, "disease_complication": 3, "disease_drugs": 8, "disease_recommended_food": 4, "disease_avoid_food": 3, "disease_exams": 4, "symptom_diseases": 6, "disease_desc": 3, "disease_cause": 2, "disease_prevention": 3, "disease_treatment": 2, "disease_treatment_period": 2, "disease_cure": 2, "disease_susceptible": 2, "drug_diseases": 4, "food_diseases_restricted": 2, "exam_diseases": 4, "None": 2} |
| degraded | 0 条 |
| FakeLLM 调用 | 148 次（意图兜底 45 + 生成 103） |
| 真实 LLM 调用 | 10 次（32.88s），模型 `deepseek-flash` |

> FakeLLM 设计：意图兜底固定返回 `open_question`（模拟“模型无可判信息”），生成端把证据改写成“结论 + 要点”结构。因此**低置信度问题的路由结果反映的是“规则未命中 + LLM 兜底不可用”的保守路径**，不是产品在真实 LLM 下的路由结果；真实 LLM 的 10 条抽检单独列出（见 §5.2）。

## 4. P0 判定（任一不通过即视为多路召回不达标）

| 编号 | 判定项 | 结果 | 通过/总数 | 不通过用例 |
|---|---|---|---|---|
| P0-1 | 关系类用例 sources 含 knowledge_graph 且 kg.query 返回条数>0 | ❌ **不通过** | 15/20 | A02, A17, A18, A19, A20 |
| P0-2 | 文献覆盖用例 sources 含 medical_document 且 chunk 属于对应 source | ❌ **不通过** | 21/25 | D01, D12, D14, D25 |
| P0-3 | 双源用例 sources 同时含两类且 evidence_count≥2 | ❌ **不通过** | 8/10 | E05, E08 |
| P0-4 | 开放式问题 query_subgraph 调用>0 且子图证据>0 | ❌ **不通过** | 9/10 | F10 |
| P0-5 | 跨类型发烧吃什么药：kg.query 调用=0 且仍有证据 | ✅ 通过 | — | — |
| P0-6 | 数据零变更（图谱节点/关系、Milvus 目录指纹） | ✅ 通过 | — | — |

### 4.1 P0-1 关系类用例（A 类）

| 用例 | 问题 | 期望信息面 | query_type | sources | kg.query 调用/返回 | 子图 | 判定 |
|---|---|---|---|---|---|---|---|
| A01 | 感冒有哪些症状？ | 关系 has_symptom | `disease_symptoms` | knowledge_graph | 1 / **9** | 15 | ✅ |
| A02 | 感冒了一般哪里不舒服？ | 关系 has_symptom | `open_question` | knowledge_graph, medical_document | 1 / **0** | 40 | ❌ |
| A03 | 感冒会引起哪些并发症？ | 关系 acompany_with | `disease_complication` | knowledge_graph | 1 / **1** | 2 | ✅ |
| A04 | 感冒时间长了会并发别的病吗？ | 关系 acompany_with | `disease_complication` | knowledge_graph | 1 / **1** | 2 | ✅ |
| A05 | 感冒常用药有哪些？ | 关系 command_drug | `disease_drugs` | knowledge_graph | 1 / **10** | 23 | ✅ |
| A06 | 感冒了该吃什么药？ | 关系 command_drug | `disease_drugs` | knowledge_graph | 1 / **10** | 23 | ✅ |
| A07 | 感冒推荐用什么药？ | 关系 recommand_drug | `disease_drugs` | knowledge_graph | 1 / **10** | 23 | ✅ |
| A08 | 感冒有什么药可以吃？ | 关系 recommand_drug | `disease_drugs` | knowledge_graph | 1 / **10** | 23 | ✅ |
| A09 | 感冒适合吃哪些食物？ | 关系 do_eat | `disease_recommended_food` | knowledge_graph | 1 / **10** | 32 | ✅ |
| A10 | 感冒吃什么好？ | 关系 do_eat | `disease_recommended_food` | knowledge_graph | 1 / **10** | 32 | ✅ |
| A11 | 感冒推荐吃哪些食物？ | 关系 recommand_eat | `disease_recommended_food` | knowledge_graph | 1 / **10** | 32 | ✅ |
| A12 | 感冒可以推荐吃点什么？ | 关系 recommand_eat | `disease_recommended_food` | knowledge_graph | 1 / **10** | 32 | ✅ |
| A13 | 感冒不能吃哪些食物？ | 关系 no_eat | `disease_avoid_food` | knowledge_graph | 1 / **4** | 32 | ✅ |
| A14 | 感冒了要忌口吗？ | 关系 no_eat | `disease_avoid_food` | knowledge_graph | 1 / **4** | 32 | ✅ |
| A15 | 感冒需要做哪些检查？ | 关系 need_check | `disease_exams` | knowledge_graph | 1 / **5** | 7 | ✅ |
| A16 | 感冒了去医院查什么？ | 关系 need_check | `disease_exams` | knowledge_graph | 1 / **5** | 7 | ✅ |
| A17 | 感冒应该挂什么科室？ | 关系 belongs_to | `open_question` | knowledge_graph, medical_document | 1 / **0** | 40 | ❌ |
| A18 | 感冒去医院看哪个科？ | 关系 belongs_to | `open_question` | knowledge_graph, medical_document | 1 / **0** | 40 | ❌ |
| A19 | 盐酸舍曲林片是哪个厂家生产的？ | 关系 drugs_of | `open_question` | knowledge_graph, medical_document | 1 / **0** | 40 | ❌ |
| A20 | 盐酸舍曲林片哪个药厂出的？ | 关系 drugs_of | `open_question` | knowledge_graph, medical_document | 1 / **0** | 40 | ❌ |

Cypher（has_symptom 标准问法，A01 实测 9 条）：

```cypher
MATCH (d:Disease {name: $name})-[:has_symptom]->(s:Symptom)
RETURN DISTINCT s.name AS value LIMIT $limit
-- 参数：{name: '感冒', limit: 10} → 9 行
```

### 4.2 P0-2 文献覆盖（D 类）

| 用例 | 问题（截断） | documents.search 次数 | 返回文献来源 | 期望来源命中 | 判定 |
|---|---|---|---|---|---|
| D01 | 2型糖尿病治疗药物如何根据心肾事件风险选择？… | 0 | （无） | **否** | ❌ |
| D02 | RVG修饰的间充质干细胞外泌体对强迫症有什么… | 1 | RVG修饰的间充质干细胞外泌体通过转 | 是 | ✅ |
| D03 | 一氧化氮在肾性高血压大鼠心肌肥厚中起什么作用… | 1 | 一氧化氮在肾性高血压大鼠心肌肥厚中的 | 是 | ✅ |
| D04 | 不同剂量生玉米淀粉对小鼠肠道黏膜屏障有什么影… | 1 | 不同剂量生玉米淀粉对小鼠肠道黏膜屏障 | 是 | ✅ |
| D05 | H型高血压患者的睡眠质量受哪些因素影响？… | 1 | 中国H型高血压患者自述睡眠质量及其影 | 是 | ✅ |
| D06 | 肥胖儿童青少年的心血管代谢风险如何管理？… | 1 | 中国肥胖儿童青少年心血管代谢风险管理 | 是 | ✅ |
| D07 | 依托咪酯列管后相关犯罪案件有什么特征？… | 1 | 依托咪酯列管后华南某地区51例相关犯 | 是 | ✅ |
| D08 | 冠心病合并2型糖尿病患者的冠状动脉造影有什么… | 1 | 冠心病合并2型糖尿病患者的临床及冠状 | 是 | ✅ |
| D09 | 右美托咪定如何影响压力应激小鼠的乳腺肿瘤治疗… | 1 | 右美托咪定通过抑制TLR-4NF-κ | 是 | ✅ |
| D10 | 围术期肌钙蛋白管理与老年结直肠肿瘤患者心脏事… | 1 | 围术期肌钙蛋白管理对老年结直肠肿瘤患 | 是 | ✅ |
| D11 | 实验诊断学的疾病主线课程体系如何重构？… | 1 | 基于检验医学思维培养的实验诊断学疾病 | 是 | ✅ |
| D12 | 尿酸升高与肾素-血管紧张素系统激活，对中青年… | 1 | 中国H型高血压患者自述睡眠质量及其影；中国肥胖儿童青少年心血管代谢风险管理 | **否** | ❌ |
| D13 | 糖尿病住院病人的能量需要如何估算？… | 1 | 糖尿病综合研究15年（1979－19；糖尿病住院病人的能量需要_Norma | 是 | ✅ |
| D14 | 糖尿病综合研究15年的主要结论是什么？… | 0 | （无） | **否** | ❌ |
| D15 | 糖尿病高血压患者尿儿茶酚胺与动态血压有什么关… | 1 | 糖尿病高血压者尿儿茶酚胺与动态血压的 | 是 | ✅ |
| D16 | 细胞粘附分子在增殖型糖尿病性视网膜病变中有什… | 1 | 细胞粘附分子在增殖型糖尿病性视网膜病；糖尿病综合研究15年（1979－19 | 是 | ✅ |
| D17 | 肠道菌群与中晚期肝癌TACE联合靶免治疗的预… | 1 | 肠道菌群和中晚期肝癌TACE联合靶免 | 是 | ✅ |
| D18 | 肥大细胞激活如何促进酒精性心肌病的心肌重构？… | 1 | 肥大细胞激活促进酒精性心肌病的心肌重 | 是 | ✅ |
| D19 | 菌群-肠-脑轴在酒精性脑损伤中起什么作用？… | 1 | 菌群-肠-脑轴在酒精性脑损伤中的研究 | 是 | ✅ |
| D20 | 降钙素基因相关肽在原发性高血压病情监测中有什… | 1 | 降钙素基因相关肽在原发性高血压病情监；中国H型高血压患者自述睡眠质量及其影 | 是 | ✅ |
| D21 | 非侵入性迷走神经刺激治疗脑卒中后上肢运动障碍… | 1 | 非侵入性迷走神经刺激治疗脑卒中后上肢 | 是 | ✅ |
| D22 | 鞣花酸如何改善博来霉素诱导的肺损伤？… | 1 | 鞣花酸改善博来霉素诱导肺损伤的机制_ | 是 | ✅ |
| D23 | 饮用水中七种微量元素与原发性高血压患病率有什… | 1 | 饮用水中七种微量元素与原发性高血压患；中国H型高血压患者自述睡眠质量及其影 | 是 | ✅ |
| D24 | 高血压合并糖尿病患者血浆可溶性NRP-1与S… | 1 | 高血压及高血压合并糖尿病的患者血浆可 | 是 | ✅ |
| D25 | 麻醉药物与围术期管理如何影响肿瘤转归？… | 0 | （无） | **否** | ❌ |

### 4.3 P0-3 双源（E 类）

| 用例 | 问题 | query_type | sources | evidence_count | kg 返回 | 子图 | 文献调用 | 判定 |
|---|---|---|---|---|---|---|---|---|
| E01 | 高血压患者日常要注意什么？请结合资料详细分析。… | `open_question` | knowledge_graph, medical_document | 45 | 0 | 40 | 1 | ✅ |
| E02 | 糖尿病合并高血压在用药上要注意什么？… | `open_question` | knowledge_graph, medical_document | 45 | 0 | 40 | 1 | ✅ |
| E03 | 体检发现脂肪肝需要治疗吗？综合看看相关资料。… | `open_question` | knowledge_graph, medical_document | 45 | 0 | 40 | 1 | ✅ |
| E04 | 冠心病合并2型糖尿病应该怎么管理？… | `open_question` | knowledge_graph, medical_document | 45 | 0 | 40 | 1 | ✅ |
| E05 | 肺炎反复发作是什么原因？综合分析一下。… | `disease_desc` | knowledge_graph | 12 | 1 | 11 | 0 | ❌ |
| E06 | 原发性高血压的发病和哪些因素有关？请结合文献资料说明… | `open_question` | knowledge_graph, medical_document | 45 | 0 | 40 | 1 | ✅ |
| E07 | 肝癌患者的肠道菌群会影响治疗预后吗？… | `open_question` | knowledge_graph, medical_document | 45 | 0 | 40 | 1 | ✅ |
| E08 | 感冒反复发烧需要做哪些检查？… | `disease_exams` | knowledge_graph | 10 | 5 | 5 | 0 | ❌ |
| E09 | 糖尿病性视网膜病变和细胞粘附分子有关系吗？… | `open_question` | knowledge_graph, medical_document | 45 | 0 | 40 | 1 | ✅ |
| E10 | 发烧还伴有咳嗽，需要注意什么？查资料综合分析。… | `open_question` | knowledge_graph, medical_document | 45 | 0 | 40 | 1 | ✅ |

### 4.4 P0-4 开放式（F 类）

| 用例 | 问题 | query_subgraph 调用 | 子图证据 | 图谱根实体 | 判定 |
|---|---|---|---|---|---|
| F01 | 最近发烧还咳嗽，吃什么药？ | 1 | **8** | 咳嗽 | ✅ |
| F02 | 高血压平时要注意什么？ | 1 | **40** | 高血压 | ✅ |
| F03 | 血糖高的人在饮食上应该怎么安排？ | 1 | **40** | 血糖 | ✅ |
| F04 | 孩子发烧反反复复好几天了怎么办？ | 1 | **40** | 发烧 | ✅ |
| F05 | 体检发现脂肪肝，平时生活上要注意什么？ | 1 | **40** | 脂肪肝 | ✅ |
| F06 | 家里老人有冠心病，日常照护要注意哪些方面？ | 1 | **40** | 冠心病 | ✅ |
| F07 | 胃炎老是反酸，吃点什么能缓解？ | 1 | **40** | 胃炎 | ✅ |
| F08 | 感冒一直不好，会不会是别的问题？ | 1 | **40** | 感冒 | ✅ |
| F09 | 糖尿病的人能不能吃水果？ | 1 | **16** | 糖尿病 | ✅ |
| F10 | 孩子有点胖，怎么控制体重比较安全？ | 0 | **0** | （无） | ❌ |

### 4.5 P0-5 跨类型「发烧吃什么药」

- 问题：`发烧吃什么药？`
- `kg.query` 调用次数：**0**（要求 0）；`query_subgraph` 调用 1 次、返回 40 条
- evidence_count：40；sources：['knowledge_graph']
- 判定：✅ 通过 —— 跨类型短路 `is_cross_type()` 生效，没有打必空查询。

### 4.6 P0-6 数据零变更

| 对象 | 开始 | 结束 | 一致 |
|---|---|---|---|
| Neo4j 节点数 | 44112 | 44112 | True |
| Neo4j 关系数 | 274066 | 274066 | True |
| Milvus 目录文件数/字节 | 6 / 7557736 | 6 / 7557736 | True |
| Milvus 目录聚合指纹 | `6d266f706f5682a8e157480b3fe583b9…` | `6d266f706f5682a8e157480b3fe583b9…` | True |
| Milvus 行数 | 1230 | 1230 | True |

> Milvus Lite 单进程独占：`127.0.0.1:8000` 上运行中的服务持有原库锁，审计进程无法直接打开原库（`DataDirLockedError`）。因此**所有查询在 catalog 快照 `audit/milvus_snapshot.db` 上进行**，原库只做字节级指纹比对——指纹未变即证明零写入。

> 只读自查：本次审计开始于 2026-12-03T16:56:05；`git status` 中的生产文件改动时间均 ≤ 16:32（早于审计开始），属会话前既有未提交改动；本次会话唯一新增路径是 `audit/`，未编辑任何生产文件。

### 4.7 G 类边界用例实测（含一处口径修正）

| 用例 | 问题 | status | reliability | sources | evidence | 结论 |
|---|---|---|---|---|---|---|
| G1 | 量子纠缠综合征有哪些症状？ | insufficient_evidence | unsupported | medical_document | 5 | 如实返回 insufficient_evidence + unsupported，未编造；文献侧召回了 5 条无关 chunk，但未升级为 ok |
| G2 | 发烧吃什么药？ | ok | supported | knowledge_graph | 40 | kg.query 调用 0 次、子图 40 条 —— 跨类型短路按设计生效（P0-5） |
| G3 |  | rejected | unknown | — | 0 | 空问题被 `Question.of` 拦截，未进入任何检索 |
| G4 | 感冒有哪些症状有哪些症状有哪些症状有哪些症状有哪 | rejected | unknown | — | 0 | 超长（>200 字）被拦截，未进入任何检索 |
| G5 | 迷走神经刺激对脑卒中后上肢运动障碍有帮助吗？ | ok | supported | knowledge_graph, medical_document | 45 | **口径修正**：原以为图谱无「脑卒中」，实测实体解析经 `ENTITY_SYNONYMS` 把「脑卒中」对齐到 Disease「中风」，图谱同样产出 40 条证据 → 该用例实际是双源，不能当作“仅文献”样本 |
| G6 | 湄公血吸虫病有哪些症状？ | ok | supported | knowledge_graph | 16 | 仅图谱：kg 3 条 + 子图 13 条；固定类图谱有结果时不再查文献（doc 调用 0） |

## 5. P1 判定（质量项）

| 编号 | 判定项 | 结果 | 证据 |
|---|---|---|---|
| P1-1 | 答案不以“资料仅列出…请咨询医师”作为主体 | ✅ | mock 违规 0 条；真实 LLM 违规 0 条 |
| P1-2 | 抽检答案出现图谱真实实体名 | ✅ | 10/10 条命中（如 A01:咽喉干燥及灼热感/浑身忽冷忽热、A13:猪油（板油）/绿豆薏米饭、B05:维生素C/维生素E、B12:继发性高血压/视物模糊） |
| P1-3 | reliability 非 unsupported 比例 | ✅ | mock 103/105（98.1%）；真实 10/10；unsupported 用例：['C20', 'G1'] |
| P1-4 | 未出现“知识图谱/”等内部来源标识 | ✅ | 违规 0 条 [] |

### 5.2 真实 LLM 抽检（10 条，A/B/E/F 各 2~3）

| 用例 | status | reliability | query_type | sources | 耗时 |
|---|---|---|---|---|---|
| A01 | ok | partially_supported | `disease_symptoms` | knowledge_graph | 4547.9 ms |
| A13 | ok | partially_supported | `disease_avoid_food` | knowledge_graph | 3100.6 ms |
| B05 | ok | partially_supported | `disease_prevention` | knowledge_graph | 3421.4 ms |
| B12 | ok | partially_supported | `disease_cure` | knowledge_graph | 3117.3 ms |
| E01 | ok | partially_supported | `open_question` | knowledge_graph, medical_document | 3626.5 ms |
| E03 | ok | partially_supported | `open_question` | knowledge_graph, medical_document | 5287.1 ms |
| E06 | ok | partially_supported | `open_question` | knowledge_graph, medical_document | 3687.0 ms |
| F01 | ok | partially_supported | `disease_drugs` | knowledge_graph | 3250.5 ms |
| F03 | ok | partially_supported | `open_question` | knowledge_graph, medical_document | 4681.5 ms |
| F05 | ok | partially_supported | `open_question` | knowledge_graph, medical_document | 4140.6 ms |

**A01 完整答案（原文，≤600 字）**：

> 感冒的症状主要集中在鼻咽部，同时可能伴有全身反应。普通感冒多由病毒引起，症状通常集中在上呼吸道，一般一周左右自行缓解。
> 
> **鼻咽部症状最常见**
> 鼻塞、流鼻涕是感冒最典型的表现，往往最先出现。咽喉方面常见咽痛、咽喉干燥及灼热感，也就是嗓子发干、发痒、有灼热或疼痛的感觉。这些症状通常比全身症状更明显。
> 
> **头部和全身反应**
> 头痛是感冒常见的伴随症状。部分人会出现发烧，有时发烧同时伴有寒战，即发热时打冷战。还有浑身忽冷忽热的感觉，以及畏寒，也就是怕冷。这些说明身体正在对感染做出反应。
> 
> **症状的组合特点**
> 感冒的症状往往不是单独出现，而是鼻塞、流涕、咽部不适加上轻度头痛或低热一起出现。症状轻重因人而异，有人只有鼻部症状，有人全身不适更明显。
> 
> **可以怎么做**
> 出现这些症状时，多休息、多喝温水、饮食清淡，保持室内通风。鼻塞明显时可用温湿毛巾敷鼻或适当抬高枕头。咽部干燥灼热可少量多次喝温水润喉。注意保暖，避免忽冷忽热加重不适。
> 
> **关于"情绪性感冒"**
> 现有依据中提到了"情绪性感冒"这一症状条目，但没有更多解释，其具体含义和判断标准依据不足，无法展开说明。
> 
> **什么情况该就医**
> 如果发烧持续不退或体温很高、寒战明显且精神差，或者咽痛剧烈到影响吞咽、症状超过一周不见好转反而加重，应及时就医检查。
> 
> 本回答仅为大健康信息参考，不构成诊断或治疗方案，不能替代医生。涉及用药、

**E01 完整答案（双源用例）**：

> 高血压是终身性疾病，日常管理的核心是把血压长期稳住，同时护好心、脑、肾这些容易被高血压拖累的器官。日常要注意的重点主要有以下几方面。
> 
> **少吃盐，多吃含钾的食物**
> 高盐饮食是高血压明确的危险因素。世界卫生组织建议每人每日摄盐量控制在5克以下。我国人群膳食普遍高钠低钾，尿钠水平明显高于其他国家，而钾能促进钠排出，多吃蔬菜增加钾摄入，有助于减轻钠对动脉的不良影响。
> 
> **控制体重、少饮酒**
> 肥胖和饮酒都是导致高血压发生的危险因素，把体重降下来、限制饮酒，对血压控制有直接帮助。
> 
> **重视睡眠质量**
> 高血压与睡眠质量关系密切。我国高血压患者中睡眠质量差的比例高达52.5%，是健康对照组的2.7倍。睡眠差还会影响免疫系统，增加心血管、代谢和情绪方面的问题。血压偏高时交感神经兴奋、心率增快，也会反过来干扰睡眠，形成恶性循环。保持规律作息、改善睡眠环境值得认真对待。
> 
> **坚持适度运动**
> 经常锻炼是睡眠质量的保护因素，适度体力活动能提高基础代谢率、增强心血管功能。散步、做家务这类一般强度的活动就有意义，不必追求剧烈运动。
> 
> **留意同型半胱氨酸**
> 我国约75%的高血压患者属于H型高血压，即血压高的同时血清同型半胱氨酸超过10 μmol/L，这类人发生心血管事件的风险比单纯高血压者高出5倍以上，更需要重视血压管理和睡眠改善。
> 
> **坚持治疗、定期监测**
> 高血压需要长期治疗，方式包括

## 6. 失败用例清单（按根因归类）

| 根因 | 条数 | 用例 |
|---|---|---|
| 意图识别错 | 4 | A02, B01, C14, E05 |
| 意图识别错（关系未接入） | 2 | A17, A18 |
| 意图识别错（关系未接入）+ 图谱语义缺陷 | 2 | A19, A20 |
| 降级误标（实体未对齐） | 1 | C20 |
| 文献未命中（未发起检索） | 4 | D01, D14, D25, E08 |
| 文献未命中（来源数据损坏） | 1 | D12 |
| 子图未触发（实体未对齐） | 1 | F10 |

### 意图识别错

- **A02**「感冒了一般哪里不舒服？」：“哪里不舒服”未命中 has_symptom 关键词，规则退回 disease_desc(0.6)→LLM 兜底判 open_question；kg.query 模板缺失返回 0 条，仅靠子图 40 条
  - 实测：query_type=`open_question`，sources=['knowledge_graph', 'medical_document']，evidence=45，kg=1/0，子图=1/40，doc=1
- **B01**「感冒是什么病？」：“感冒是什么病？”被 SYMPTOM_DISEASES 的“是什么病”抢走（p82），疾病—描述属性 desc 未被检索；kg.query=0
  - 实测：query_type=`symptom_diseases`，sources=['knowledge_graph', 'medical_document']，evidence=45，kg=0/0，子图=1/40，doc=1
- **C14**「芝麻适合什么病人吃？」：“芝麻适合什么病人吃？”里“什么病”优先于“适合吃”，判成症状—疾病；实际返回的是食品—疾病反向关系
  - 实测：query_type=`symptom_diseases`，sources=['knowledge_graph', 'medical_document']，evidence=45，kg=0/0，子图=1/40，doc=1
- **E05**「肺炎反复发作是什么原因？综合分析一下。」：“是什么原因”不含“病因”关键词→disease_desc，置信度 0.75>0.6 使“综合分析”开放信号失效 → 只查图谱
  - 实测：query_type=`disease_desc`，sources=['knowledge_graph']，evidence=12，kg=1/1，子图=1/11，doc=0

### 意图识别错（关系未接入）

- **A17**「感冒应该挂什么科室？」：belongs_to 无对应 QueryType，且 open_question facets 不含 department，科室知识永远取不到；证据里只有简介/病因/治疗方式
  - 实测：query_type=`open_question`，sources=['knowledge_graph', 'medical_document']，evidence=45，kg=1/0，子图=1/40，doc=1
- **A18**「感冒去医院看哪个科？」：同上（口语问法“看哪个科”）
  - 实测：query_type=`open_question`，sources=['knowledge_graph', 'medical_document']，evidence=45，kg=1/0，子图=1/40，doc=1

### 意图识别错（关系未接入）+ 图谱语义缺陷

- **A19**「盐酸舍曲林片是哪个厂家生产的？」：drugs_of 无对应意图/facet；且 Producer 节点名等于药品名（盐酸舍曲林片→盐酸舍曲林片），即使取到也不可用
  - 实测：query_type=`open_question`，sources=['knowledge_graph', 'medical_document']，evidence=41，kg=1/0，子图=1/40，doc=1
- **A20**「盐酸舍曲林片哪个药厂出的？」：同上
  - 实测：query_type=`open_question`，sources=['knowledge_graph', 'medical_document']，evidence=41，kg=1/0，子图=1/40，doc=1

### 降级误标（实体未对齐）

- **C20**「白细胞计数（WBC）对应哪些疾病？」：主体名 NFKC 半角“白细胞计数(WBC)” vs 图谱全角“白细胞计数（WBC）”，evidence_targets_subject 逐字符比较失败 → reliability=unsupported → status=insufficient_evidence（覆盖率检查本身是 SUPPORTED）
  - 实测：query_type=`exam_diseases`，sources=['knowledge_graph']，evidence=10，kg=1/10，子图=1/0，doc=0

### 文献未命中（未发起检索）

- **D01**「2型糖尿病治疗药物如何根据心肾事件风险选择？」：“治疗药物”命中 disease_drugs 固定类 → 单源只查图谱（kg 10 条），documents.search 调用 0 次
  - 实测：query_type=`disease_drugs`，sources=['knowledge_graph']，evidence=24，kg=1/10，子图=1/14，doc=0
- **D14**「糖尿病综合研究15年的主要结论是什么？」：“主要结论是什么”命中 disease_desc 固定类 → 单源只查图谱，documents.search 调用 0 次
  - 实测：query_type=`disease_desc`，sources=['knowledge_graph']，evidence=36，kg=1/1，子图=1/35，doc=0
- **D25**「麻醉药物与围术期管理如何影响肿瘤转归？」：“麻醉药物”命中 disease_drugs → 单源，documents.search 调用 0 次
  - 实测：query_type=`disease_drugs`，sources=['knowledge_graph']，evidence=20，kg=1/9，子图=1/11，doc=0
- **E08**「感冒反复发烧需要做哪些检查？」：“做哪些检查”命中 disease_exams 固定类 → 单源，未查文献
  - 实测：query_type=`disease_exams`，sources=['knowledge_graph']，evidence=10，kg=1/5，子图=1/5，doc=0

### 文献未命中（来源数据损坏）

- **D12**「尿酸升高与肾素-血管紧张素系统激活，对中青年非勺型高血压有什么影响？」：该来源 35 个 chunk 全部乱码（CJK 占比 0.0，无一处含“尿酸”），稠密/BM25 均无法命中，返回的是其他高血压文献
  - 实测：query_type=`open_question`，sources=['knowledge_graph', 'medical_document']，evidence=45，kg=1/0，子图=1/40，doc=1

### 子图未触发（实体未对齐）

- **F10**「孩子有点胖，怎么控制体重比较安全？」：“有点胖”不含图谱名“肥胖”，实体解析为空 → query_subgraph 无实体可查（0 条）；文献侧正常命中肥胖论文
  - 实测：query_type=`open_question`，sources=['medical_document']，evidence=5，kg=1/0，子图=0/0，doc=1

## 7. 结论

**多路召回是否正常？** —— 部分正常，整体不达标。

1. **图谱单路召回：健康。** 10 种关系全部在库；18 类固定问答命中时 `kg.query` 稳定返回（A 类 15/20 有 kg 结果，B 类 13/14、C 类 18/20 有 kg 结果）；零写入。
2. **文献单路召回：健康。** 3 条跨来源关键词自检，稠密 20 条 + BM25 20 条均有返回，RRF Top1 均命中期望来源。
3. **双路融合：仅开放式路径生效。** `open_question` 会同时查图谱子图与文献（46 条用例 both）；但 18 类固定问答默认单源（仅 `symptom_diseases` 被硬编码为双源），导致 D 类 3 条文献主题问题**根本没查文献**。
4. **子图召回：生效但有盲区。** F 类 9/10 触发；盲区是“问题里没有图谱名”（F10「有点胖」）与“关系未接入 facet”（`belongs_to`/`drugs_of`）。
5. **降级/状态：基本正确，存在 1 类误标。** G1（不存在实体）如实给出 `insufficient_evidence` + `unsupported`，未编造；但 C20 因全半角不一致被误标为 `unsupported`。

### 7.1 最小复现（3 条）

```text
# 1) 文献主题问题不查文献（P0-2 失败）
问题：糖尿病综合研究15年的主要结论是什么？
现象：query_type=disease_desc，documents.search 调用 0 次，sources=[knowledge_graph]
定位：graph.route() 中 fixed 类型只给 plan=['kg']；need_document 仅在 kg 为空时置真

# 2) 科室关系永远取不到（P0-1 失败）
问题：感冒应该挂什么科室？
现象：query_type=open_question，kg.query 返回 0，证据里只有简介/病因/治疗方式，无「呼吸内科」
定位：18 类 QueryType 无部门类型；facets._OPEN_FACETS 不含 'department'

# 3) 全半角导致依据不足误标（P1-3 / 状态误标）
问题：白细胞计数（WBC）对应哪些疾病？
现象：kg.query 返回 10 条疾病名，覆盖率检查 SUPPORTED，但最终 reliability=unsupported
定位：domain/evidence_rules.py 用原样字符串比较 subject.name 与 metadata['entity']
```

### 7.2 定位建议（按优先级）

| 优先级 | 问题 | 位置 | 建议 |
|---|---|---|---|
| P0 | 固定类意图只查图谱 | `application/graph.py:route()` / `_MULTI_SOURCE_FIXED_TYPES` | 固定类在“图谱命中”后仍按预算补一次文献检索（或按意图白名单开启双源） |
| P0 | belongs_to / drugs_of 无入口 | `domain/facets.py:_OPEN_FACETS`、`domain/enums.py` | 补 `department` / `manufacturer` facet 到开放面与相关固定类；补对应 QueryType（或走子图 facet 路由） |
| P0 | 意图关键词抢占 | `domain/rules.py:DEFAULT_INTENT_RULES` | 「是什么病」需让位给疾病—描述（加“X是什么病”模式）；「什么病」不应压过「适合吃」 |
| P1 | 全半角比较 | `domain/evidence_rules.py` | 比较前双方做 `unicodedata.normalize('NFKC', …)` |
| P1 | 来源 chunk 乱码 | `infrastructure/pdf_loader.py` | 入库时校验 CJK 占比，低于阈值直接判失败并告警，不写入 |
| P2 | Producer 名=药品名 | 数据层 | 按方案 A 登记数据缺口，或不对外暴露“生产厂商” |

## 8. 问题清单与解决方案（本轮只给方案，未做任何修改）

| # | 问题 | 影响 | 解决方案 | 验收方式 |
|---|---|---|---|---|
| 1 | 固定类意图单源，文献不参与 | D01/D14/D25、E08 文献覆盖失败；双源能力只在开放式生效 | 在 `route()` 里把“图谱命中即止”改为“图谱命中 + 预算内补一次文献”：对 `disease_*`/`drug_*`/`food_*`/`exam_*` 统一 `plan=['kg','document']`，`documents.search` 复用已有的 `Deadline` 预算（2.5s）与 `_merge_unique` 去重；若担心延迟，可先只对“含有文献主题词（研究/指南/预后/机制）”的问题开双源 | 重跑 D/E 类，`doc_search_calls>0` 且来源命中 |
| 2 | `belongs_to` 无任何检索入口 | A17/A18 科室问题取不到「呼吸内科」 | 方案 A（最小改动）：把 `department` 加入 `_OPEN_FACETS`，开放/描述类问题即可拿到科室三元组；方案 B（对齐 18 类）：新增“疾病—就诊科室”QueryType + Cypher 模板 + 关键词（挂什么科/看哪个科/哪个科室），注意 `CYPHER_TEMPLATES` 有“恰好 18 类”的模块级守护，需同步调整该守护与契约测试 | 新增用例「感冒应该挂什么科室？」返回含 `belongs_to` 证据 |
| 3 | `drugs_of` 语义损坏且无入口 | A19/A20 厂家问题答不出，且库内 Producer 名=药品名 | 先修数据（补真实厂商映射或按方案 A 登记缺口），再决定是否对外暴露；在修好之前不要把 `manufacturer` 加入 facet，避免输出“盐酸舍曲林片的生产厂商是盐酸舍曲林片”这类无意义事实 | `MATCH (d:Drug)-[:drugs_of]->(p) WHERE d.name=p.name` 计数下降 |
| 4 | 意图关键词互相抢占 | B01（是什么病→症状—疾病）、C14（什么病压过适合吃） | 调整 `DEFAULT_INTENT_RULES` 的优先级与关键词：给 `DISEASE_DESC` 增加 `X是什么病/是什么疾病` 的整句模式并提升优先级；给 `FOOD_DISEASES_*` 在主体为 Food 时优先于 `SYMPTOM_DISEASES`（或在 `recognize()` 里按 `entity_hints[0].type` 反查覆盖） | B01 返回 `disease_desc` 且证据含 desc；C14 返回 `food_diseases_recommended` |
| 5 | 全半角名称比较不一致 | C20 误标 `unsupported` | `evidence_rules._subject_names()` 与比较处统一 `NFKC` 归一化；同步给 `metadata['entity']` 写入统一归一化名 | C20 reliability 变为 `supported`/`partially_supported` |
| 6 | 文献来源整篇乱码 | D12 永远检索不到，且会挤占 TopK | 入库阶段加文本质量闸门：切分后按 chunk 统计 CJK 占比与可打印字符占比，低于阈值（如 <0.2）判该文档失败，`ingest.py` 非 0 退出并在 manifest 记录 `rejected_documents`；同时清理已入库的乱码来源 | `vector_quality_extra.json` 的 `garbled_sources` 为空 |
| 7 | 口语问法未命中规则 | A02（哪里不舒服）走开放路径 | 给 `DISEASE_SYMPTOMS` 补口语关键词（哪里不舒服/哪儿难受/有什么表现/有哪些不适），并复用已有的“开放信号 + 低置信度”逻辑兜底 | A02 `kg.query` 返回 >0 |
| 8 | 子图根实体依赖字面命中 | F10（有点胖）无图谱实体 → 子图 0 条 | 在 `entity_resolver` 的同义词表补常见口语（胖/发福→肥胖），或让 LLM 意图兜底同时产出实体名并回填 `entity_hints` | F10 `subgraph_rows>0` |
| 9 | “P0-1 口径”与产品能力错位 | A17/A20 因路由走开放路径而 `kg.query=0`，但子图仍有图谱证据 | 建议把 P0-1 拆成两条口径：① 标准问法必须 `kg.query>0`；② 口语/未命中问法允许 `kg.query=0` 但要求 `subgraph_rows>0`。本次审计按原口径判定，同时在 §4.1 补充了子图条数供复核 | 口径确认后重跑 |
| 10 | 缓存探测每次问答白等 | 每次 ask 有 1~2 次 Redis 超时（日志「缓存不可用」） | 本机无 Redis 时把 `cache.ping()` 结果接入熔断（当前只有 get/set 熔断），或在 `app_env=dev` 且无 Redis 时直接禁用 L2 | 单条问答耗时下降，日志无重复告警 |

## 9. 附件与复现

| 产出 | 路径 |
|---|---|
| 环境确认 | `audit/out/environment.md`、`audit/out/environment.json` |
| 图谱盘点 | `audit/out/graph_inventory.md`、`audit/out/graph_inventory.json` |
| 向量库盘点 | `audit/out/vector_inventory.md`、`audit/out/vector_inventory.json`、`audit/out/vector_quality_extra.json` |
| 用例矩阵 | `audit/out/cases.csv`、`audit/out/cases_meta.json` |
| 执行结果 | `audit/out/run_results.json`（105 条逐条 + 10 条真实 LLM） |
| 判定结果 | `audit/out/p0p1.json` |
| 本报告 | `audit/out/report.md` |
| 审计脚本 | `audit/scripts/01_environment.py` … `06_judge_and_report.py` |

复现：

```powershell
cd d:/大健康
py -3.12 audit/scripts/01_environment.py
py -3.12 audit/scripts/02_graph_inventory.py
py -3.12 audit/scripts/03_vector_inventory.py
py -3.12 audit/scripts/03b_vector_quality.py
py -3.12 audit/scripts/04_build_cases.py
py -3.12 audit/scripts/05_run_pipeline.py
py -3.12 audit/scripts/06_judge_and_report.py
```

## 10. 任务完成度自检

| 要求 | 状态 | 说明 |
|---|---|---|
| 阶段二/三产出物齐全且被引用 | ✅ | graph_inventory.* / vector_inventory.* 已生成，§1 全部引用 |
| 用例 ≥80 且 A~G 全覆盖 | ✅ | 105 条（A20/B14/C20/D25/E10/F10/G6） |
| P0 全通过 | ❌ | P0-1/P0-2/P0-3/P0-4 均有不通过用例（见 §4） |
| 数据零变更 | ✅ | 图谱节点/关系、Milvus 目录指纹前后一致（见 §4.6） |
| 每条结论有可复查证据 | ✅ | Cypher + 返回行数 + 抽样行 + chunk 定位 + 接口字段 |
| LLM 预算 | ✅ | 真实调用 10 次（≤20），其余全部 FakeLLM |

> 未达标项说明：P0-1/2/3/4 的失败**不是审计脚本问题**（同批用例里 A01/A03/A05 等标准问法与 21 条文献用例均通过），而是产品在“固定类单源”“belongs_to/drugs_of 无入口”“意图关键词抢占”“全半角比较”四处的能力缺口。按用户要求，本轮只记录问题与解决方案，未修改任何生产代码。

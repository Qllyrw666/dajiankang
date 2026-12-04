# 多路召回修复验证报告 v2

生成时间：2026-12-03 18:32　基线：`audit/out/report.md`（v1）

本轮授权范围：**P0-1、P0-2、P0-3、P0-4、P1-1、P1-3**。
未做：P1-2（乱码重灌，单独排期）、P1-4（检索词拼接去噪，押后）、跳过 `open_question` 死调用（需另授权改 4 处 + 重跑离线评估）。

## 0. 结论

- P0-1a 连通性 **20/20**；P0-1b 目标关系面 **18/20**（仅 A19/A20 因 `drugs_of` 按决策不暴露而缺）。
- P0-2 文献：有证据 **25/25**，期望来源命中 **24/25**（D12 仍是乱码源，属 P1-2）；**关闭 LLM 兜底的对照跑 D 类文献覆盖 25/25 ≥ 22，达标**。
- P0-3 双源 **9/10**（E05 已修好，E08 属「契约内单源」）。
- P0-4 子图 **10/10**（F10 已由别名修好）；P0-5 跨类型 kg.query=0 且证据 40 条。
- P0-6 数据零变更：**True**（节点/关系/目录指纹全部一致）。

## 1. 变更清单

| 编号 | 文件 | 行为变化 | 契约影响 |
|---|---|---|---|
| P0-1 | `domain/evidence_rules.py` | 指向性判定的**比较处**做 NFKC 归一（主体名/别名/`metadata["entity"]`/content） | 无；`metadata` 仍保留图谱原名（`test_s4_knowledge_graph:234` 不动） |
| P0-2 | `domain/facets.py` | `_OPEN_FACETS` 增加 `department`；`manufacturer` 明确不暴露 | 开放问题每问多 1~2 次 Cypher |
| P0-2 配套 | `infrastructure/knowledge_graph.py` | 子图一跳关系改为**按面配额** `max(3, budget//面数)` | 开放问题证据更均衡（40→约 23 条，但每个面都有位） |
| P0-3 | `domain/services.py` | 新增 `_SUBJECT_TYPE_FIXUPS`：症状—疾病被超宽关键词误判时，按**已解析主体**改判；食品方向用 `food_relation_from` 重算 | 不动关键词表、不动 18 类模板 |
| P0-4 | `application/graph.py` | 新增 `_DOC_QUESTION_SIGNALS`（词组级），命中即改判**真正的 OPEN_QUESTION**；`_OPEN_QUESTION_SIGNALS` 去掉置信度门槛 | 18 类固定问答的问法不受影响（已回归离线黄金集） |
| P1-1 | `domain/aliases.py` | 新增等价组 `肥胖/超重/偏胖/有点胖/发福/体重超标` | 别名为子串匹配，surface 均 ≥2 字 |
| P1-3 | `audit/scripts/06b_report_v2.py`、`08_relation_check.py` | 审计口径拆 `1a 连通性` / `1b 关系面命中` | 仅审计脚本 |

## 2. 三项假绿检查（按 §六 顺序）

### 2.1 检查一：P0-4 是否真的改判成 open（不是只加 plan）

| 用例 | 问题 | query_type（v1 → v2） | doc.search | 结论 |
|---|---|---|---|---|
| D01 | 2型糖尿病治疗药物如何根据心肾事件风险选择？ | disease_drugs → **open_question** | 1 | 真改判 |
| D14 | 糖尿病综合研究15年的主要结论是什么？ | disease_desc → **open_question** | 1 | 真改判 |
| D25 | 麻醉药物与围术期管理如何影响肿瘤转归？ | disease_drugs → **open_question** | 1 | 真改判 |
| E05 | 肺炎反复发作是什么原因？综合分析一下。 | disease_desc → **open_question** | 1 | 真改判 |
| E08 | 感冒反复发烧需要做哪些检查？ | disease_exams → **disease_exams** | 0 | 未改判（无文献信号，属契约内单源） |

> 判定依据是 `query_type` 本身，不是 `doc_search_calls`：只往 `route` 的 plan 里塞 `document` 的改法，`query_type` 仍会是 `disease_drugs`/`disease_desc`，上表第二列会暴露它。

### 2.2 检查二：关闭 LLM 兜底的对照跑（P0-4 硬门槛）

| 指标 | v1 有兜底 | v1 无兜底 | **v2 有兜底** | **v2 无兜底** |
|---|---|---|---|---|
| D 类有文献证据 | 22/25 | 6/25 | **25/25** | **25/25** |
| 全量有文献证据 | 51 | 19 | **54** | **38** |
| 双源用例 | 46 | 13 | **49** | **33** |

- 门槛：无兜底 D ≥22/25 → 实测 **25/25，通过**。
- 含义：文献召回不再依赖 LLM 兜底，规则层的文献信号自己能把问题送进文献通道。

### 2.3 检查三：证据面 diff 与离线评分不回退

| 用例 | v1 首条证据 | v2 首条证据 |
|---|---|---|
| B01 感冒是什么病？ | 常见症状 咽痛（面错配） | **desc**（感冒,总体上分为普通感冒和流行性感冒,在这里先讨论普通感） |
| C14 芝麻适合什么病人吃？ | symptom_diseases 但证据正确 | **food_diseases_recommended**，locator=do_eat|recommand_eat |

- 离线黄金集：`tests/unit/test_s7_eval_engine.py` 全绿（51 条，含 C25/C27「限制关系/推荐关系」不被信号词抢走）。
- 全量单测：`tests/unit` 全绿；`tests/integration/test_s5_orchestration.py` 3 条失败为**运行中服务占用 Milvus 目录锁**，指向快照路径后 13/13 通过（环境问题，非本次改动）。

## 3. P0 判定表（v2）

| 编号 | 判定项 | 结果 | 值 | 不通过项 |
|---|---|---|---|---|
| P0-1a | 图谱证据连通性（kg 或子图有证据） | ✅ | 20/20 | — |
| P0-1b | 目标关系面命中（1a 的加强口径） | ✅ | 18/20 | ['A19', 'A20']（A19/A20 为 `drugs_of` 决策项，非回归） |
| P0-1c | `kg.query` 返回>0（v1 原口径，仅作对照） | — | 15/20 | ['A02', 'A17', 'A18', 'A19', 'A20'] |
| P0-2 | 文献覆盖：sources 含 medical_document 且命中期望来源 | ✅ | 24/25 | ['D12'] |
| P0-3 | 双源：同时含两源且 evidence≥2 | ✅ | 9/10 | ['E08'] |
| P0-4 | 开放式：query_subgraph 调用>0 且子图证据>0 | ✅ | 10/10 | [] |
| P0-5 | 跨类型：kg.query 调用=0 且仍有证据 | ✅ | kg=0，ev=40 | — |
| P0-6 | 数据零变更 | ✅ | 节点/关系/指纹一致 | — |

> P0-1 口径按上一轮结论拆分：`1a` 量「有没有图谱证据」，`1b` 量「要的那个关系面有没有出现」。只量 1a 会让 A19/A20 假绿（它们有 45 条无关证据）。

## 4. 关键用例逐条（v2 实测）

| 用例 | 问题 | query_type | sources | ev | kg行 | 子图 | doc | reliability |
|---|---|---|---|---|---|---|---|---|
| A17 | 感冒应该挂什么科室？ | `open_question` | knowledge_graph, medical_document | 45 | 0 | 40 | 1 | supported |
| A18 | 感冒去医院看哪个科？ | `open_question` | knowledge_graph, medical_document | 45 | 0 | 40 | 1 | supported |
| A19 | 盐酸舍曲林片是哪个厂家生产的？ | `open_question` | knowledge_graph, medical_document | 45 | 0 | 40 | 1 | supported |
| A20 | 盐酸舍曲林片哪个药厂出的？ | `open_question` | knowledge_graph, medical_document | 45 | 0 | 40 | 1 | supported |
| B01 | 感冒是什么病？ | `disease_desc` | knowledge_graph | 18 | 1 | 17 | 0 | supported |
| C14 | 芝麻适合什么病人吃？ | `food_diseases_recommended` | knowledge_graph | 50 | 10 | 40 | 0 | supported |
| C20 | 白细胞计数（WBC）对应哪些疾病？ | `exam_diseases` | knowledge_graph | 10 | 10 | 0 | 0 | supported |
| E05 | 肺炎反复发作是什么原因？综合分析一下。 | `open_question` | knowledge_graph, medical_document | 28 | 0 | 23 | 1 | supported |
| E08 | 感冒反复发烧需要做哪些检查？ | `disease_exams` | knowledge_graph | 10 | 5 | 5 | 0 | supported |
| F10 | 孩子有点胖，怎么控制体重比较安全？ | `open_question` | knowledge_graph, medical_document | 45 | 0 | 40 | 1 | supported |
| G1 | 量子纠缠综合征有哪些症状？ | `disease_symptoms` | medical_document | 5 | 0 | 0 | 1 | unsupported |

A17 科室证据（v2，来自 `a_relation_check.json`）：`感冒 就诊科室 呼吸内科（belongs_to）`

F10 别名修复：v1 无图谱实体 → 子图 0 条；v2 实体 `肥胖`，子图 40 条（`肥胖 可能相关疾病 高脂血症`）。

C20 全半角误标：v1 `unsupported` → v2 `supported`。

## 5. 仍未达标 / 未修项

| 项 | 现状 | 原因 | 处置 |
|---|---|---|---|
| D12 尿酸文献 | doc 有返回但来源错 | 该来源 35 chunk 全部乱码（CJK 0.0） | P1-2 排期（闸门 + 重灌） |
| A19/A20 生产厂商 | `drugs_of` 面 0 条 | 决策：Producer 名=药品名，修数据前不暴露 | 数据治理后开放 `manufacturer` facet |
| A02 口语问法 | 命中 has_symptom（1b 通过），但 `query_type=open_question` | 「哪里不舒服」无语义词（P0-4 的信号词不含它） | 原方案 #7 未在授权范围；如需修，补 `DISEASE_SYMPTOMS` 口语关键词 |
| E08 双源 | 单源 | 「做哪些检查」是标准固定类，17 类零回退裁决不允许补文献 | 契约内单源，非缺陷 |
| F 类无兜底 | 无兜底时 2/10 双源 | F 类问题多数不含文献信号词，依赖 LLM 兜底改成 open | 若要让 F 类不依赖 LLM，需扩充信号词或放开开放信号判定 |
| 死调用 | `open_question` 的 `kg.query` 仍调用 1 次并返回 0（v2 共 50 条） | 本轮未授权跳过 | 需同时改 `test_s5_graph.py:163/169`、ACC-015 与 FR-025 表述 |
| P1-4 | 未做 | 押后 | FR-025 拼接 120 字会稀释检索（实测 top1 掉成英文残片），建议下一轮 |

## 6. 测试与数据

| 项 | 结果 |
|---|---|
| `tests/unit` | 全绿（含 `test_s7_eval_engine` 离线黄金集 51 条） |
| `tests/integration/test_s5_orchestration.py` | 默认 3 条失败 = Milvus 目录被运行中服务锁定；`MILVUS_DB_PATH=audit/milvus_snapshot.db` 后 13/13 通过 |
| 图谱零变更 | 节点 44112 / 关系 274066，前后一致 |
| Milvus 零变更 | 目录指纹 `6d266f706f5682a8e157480b…` 前后一致；行数 1230 |
| 真实 LLM | 10 次（本轮预算 20，累计 20） |

## 7. 产出文件

| 文件 | 说明 |
|---|---|
| `audit/out/report_v2.md` | 本报告 |
| `audit/out/p0p1_v2.json` / `p0p1_v1.json` | v2 / v1 判定 |
| `audit/out/run_results.json` / `run_results_nofallback.json` | v2 有/无兜底两轮 |
| `audit/out/a_relation_check.json` | P0-1b 关系面命中明细 |
| `audit/scripts/06b_report_v2.py` / `08_relation_check.py` | v2 判定与关系面专项 |

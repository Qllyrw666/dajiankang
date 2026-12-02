# S4 · 18 类固定问答 Cypher 模板（确认版）

> 依据：`图谱关系映射表.md`（确认版）、`图谱映射复核报告.md`、`图谱Schema.md`（S2 只读探查）
> 代码：`contexts/medical_qa/infrastructure/cypher_templates.py`
> 实测：2026-12-02 对 Neo4j `ai0923` 逐类只读试跑，**18/18 类返回非空结果**；
> 查询前后节点数 **44,112 → 44,112**（零写入）。
> 关系名一律保留库中原始拼写（`acompany_with` / `recommand_*` / `command_drug`），不改名。

## 一、统一约束

| 项 | 约定 |
|---|---|
| 参数 | 仅 `$name`（实体名）、`$limit`（返回上限，适配器钳制到 1~100） |
| 返回列 | 统一 `RETURN DISTINCT ... AS value` |
| 白名单 | `dict[QueryType, CypherTemplate]`；模块级断言恰好覆盖 18 类 `FIXED_QUERY_TYPES`，不多不少 |
| 只读 | 每条模板经 `Neo4jReadOnlyClient.assert_read_only()`；会话强制 `READ_ACCESS` |
| 防注入 | 实体名只作 `$name` 参数，**绝不拼接进 Cypher**；适配器另有危险字符纵深校验 |
| 属性类 | `Disease` 属性；`cure_way` 是 `list`，由适配器摊平成多条 Evidence |
| 空值 | 占位符 `—` / 空串 / `null` 由适配器过滤，不作为依据返回 |
| 无依据 | 空结果返回 `[]`，不编造内容；「信息不足」提示由 S5 降级链生成 |

## 二、方案 A 三条规则

1. **限制优先（10.1）**：推荐侧取 `do_eat ∪ recommand_eat`，但加
   `WHERE NOT EXISTS { MATCH (d)-[:no_eat]->(f) }`，排除同时被标忌吃的食品
   （全库 201 对宜忌矛盾）；限制侧只用 `no_eat`，不混入推荐关系。
2. **并集 DISTINCT**：`command_drug` 与 `recommand_drug` 重叠 14,376 对（98.2%），
   `do_eat`（宜吃食材）与 `recommand_eat`（推荐食谱）语义不同且零重叠 → 必须并集 + `DISTINCT`；
   全部 18 类 `RETURN DISTINCT`，顺带解决「胎膜早破」2 个同名节点。
3. **无依据降级（10.3）**：饮食类仅 63.3% 疾病有数据、食品限制类仅 4.9% 可反查，
   空结果必须返回空 Evidence 列表，不得虚构、不得把推测写成事实。

## 三、18 类模板清单

### 属性类（第 3~9 类，共用骨架）

```cypher
MATCH (d:Disease {name: $name}) RETURN DISTINCT d.<属性> AS value LIMIT $limit
```

| # | QueryType | `<属性>` | locator | 需求条款 | 样例实体 | 实测 |
|---|---|---|---|---|---|---|
| 3 | `DISEASE_CAUSE` | `cause` | `cause` | FR-006 | 难产 | 1 条 |
| 4 | `DISEASE_PREVENTION` | `prevent` | `prevent` | FR-007 | 难产 | 1 条 |
| 5 | `DISEASE_TREATMENT_PERIOD` | `cure_lasttime` | `cure_lasttime` | FR-008 | 难产 | 1 条 |
| 6 | `DISEASE_TREATMENT` | `cure_way` | `cure_way` | FR-009 | 难产 | 1 行（list → 2 条） |
| 7 | `DISEASE_CURE` | `cure_prob` | `cure_prob` | FR-010 | 难产 | 1 条 |
| 8 | `DISEASE_SUSCEPTIBLE` | `easy_get` | `easy_get` | FR-011 | 难产 | 1 条 |
| 9 | `DISEASE_DESC` | `desc` | `desc` | FR-012 | 难产 | 1 条 |

> 属性名只取自 `_DISEASE_PROPERTIES` 白名单常量；`—` 等占位符在适配器中过滤。

### 关系类（第 1、2、10~18 类）

**1 疾病—症状（FR-004）**
```cypher
MATCH (d:Disease {name: $name})-[:has_symptom]->(s:Symptom)
RETURN DISTINCT s.name AS value LIMIT $limit
```

**2 症状—疾病（FR-005，反向）**
```cypher
MATCH (d:Disease)-[:has_symptom]->(s:Symptom {name: $name})
RETURN DISTINCT d.name AS value LIMIT $limit
```

**10 疾病—并发症（FR-013）**
```cypher
MATCH (d:Disease {name: $name})-[:acompany_with]->(c:Disease)
RETURN DISTINCT c.name AS value LIMIT $limit
```

**11 疾病—忌吃食品（FR-015，限制侧）**
```cypher
MATCH (d:Disease {name: $name})-[:no_eat]->(f:Food)
RETURN DISTINCT f.name AS value LIMIT $limit
```

**12 疾病—宜吃食品（FR-014，并集 + 限制优先）**
```cypher
MATCH (d:Disease {name: $name})-[:do_eat|recommand_eat]->(f:Food)
WHERE NOT EXISTS { MATCH (d)-[:no_eat]->(f) }
RETURN DISTINCT f.name AS value LIMIT $limit
```

**13 食品—疾病 / 限制（FR-016，反向）**
```cypher
MATCH (d:Disease)-[:no_eat]->(f:Food {name: $name})
RETURN DISTINCT d.name AS value LIMIT $limit
```

**14 食品—疾病 / 推荐（FR-016，并集 + 限制优先，反向）**
```cypher
MATCH (d:Disease)-[:do_eat|recommand_eat]->(f:Food {name: $name})
WHERE NOT EXISTS { MATCH (d)-[:no_eat]->(f) }
RETURN DISTINCT d.name AS value LIMIT $limit
```

**15 疾病—药品（FR-017，并集 DISTINCT）**
```cypher
MATCH (d:Disease {name: $name})-[:command_drug|recommand_drug]->(g:Drug)
RETURN DISTINCT g.name AS value LIMIT $limit
```

**16 药品—疾病（FR-018，并集 DISTINCT，反向）**
```cypher
MATCH (d:Disease)-[:command_drug|recommand_drug]->(g:Drug {name: $name})
RETURN DISTINCT d.name AS value LIMIT $limit
```

**17 疾病—检查（FR-019）**
```cypher
MATCH (d:Disease {name: $name})-[:need_check]->(k:Check)
RETURN DISTINCT k.name AS value LIMIT $limit
```

**18 检查—疾病（FR-020，反向）**
```cypher
MATCH (d:Disease)-[:need_check]->(k:Check {name: $name})
RETURN DISTINCT d.name AS value LIMIT $limit
```

> **不使用 `drugs_of`**：该关系实际是 `Drug → Producer`（14.6.2，数据异常），
> 药品—疾病只能由两种药品关系反向查询；厂商缺口按方案 A 登记待补录，S7 单列。

## 四、名称归一化差异兜底

`domain` 的 `Question` / `HealthEntity` 用 NFKC 归一化，会把全角括号 `（）` 转成半角 `()`，
而图谱存的是全角名（如 `血管性血友病因子抗原（vWF:,Ag）`），精确匹配会落空。
`Neo4jKnowledgeGraphAdapter` 在精确匹配返回空时，按白名单标签常量反查图谱原始名称
（`MATCH (n:<Label>) WHERE n.name CONTAINS $fragment RETURN DISTINCT n.name AS name LIMIT $limit`），
再用原始名重试同一模板；反查失败仍返回 `[]`，不伪装成依赖故障。
`GraphEntityResolver` 侧同样做 NFKC 归一化后匹配，链路闭环。

## 五、结果映射

每条 `value` 行 → 一条 `Evidence`：

| 字段 | 值 |
|---|---|
| `content` | 规范化后的 `value`（list 摊平、占位符过滤、按内容去重） |
| `source_type` | `KNOWLEDGE_GRAPH` |
| `source_name` | `知识图谱/<subject_label>` |
| `locator` | 关系名或 Disease 属性名 |
| `score` | `1.0` |
| `metadata` | `query_type` / `entity` / `entity_type` / `subject_label` / `locator`（不含 URI、口令、Cypher、堆栈） |

非 18 类固定问答（`OPEN_QUESTION` / `DIRECT_ANSWER` / `REJECTED` / `UNKNOWN`）不生成任何 Cypher，直接返回 `[]`。

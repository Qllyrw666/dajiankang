# 智能问答系统知识图谱 — Schema 探查报告（S2-1）

> 来源：Neo4j `ai0923` 库，**只读探查**；样例值已截断，每个标签最多 2 条。
> 本报告用于 S4 编写 18 类 Cypher 模板，请确认后再定稿。

## 1. 概览

| 指标 | 值 |
|---|---|
| 节点总数（探查前 / 后） | 44112 / 44112 |
| 节点标签数 | 7 |
| 关系类型数 | 10 |
| 零写入校验 | 通过（前后一致） |

## 2. 节点标签、属性与样例值

### `Check` — 3353 个节点

| 属性名 | 类型 |
|---|---|
| `name` | `str` |

样例值（截断预览）：

- 样例 1: name=血管性血友病因子抗原（vWF:,Ag）
- 样例 2: name=泪液电解质

### `Department` — 54 个节点

| 属性名 | 类型 |
|---|---|
| `name` | `str` |

样例值（截断预览）：

- 样例 1: name=皮肤科
- 样例 2: name=外科

### `Disease` — 8808 个节点

| 属性名 | 类型 |
|---|---|
| `cause` | `str` |
| `cure_department` | `list` |
| `cure_lasttime` | `str` |
| `cure_prob` | `str` |
| `cure_way` | `list` |
| `desc` | `str` |
| `easy_get` | `str` |
| `name` | `str` |
| `prevent` | `str` |

样例值（截断预览）：

- 样例 1: cure_prob=约40%; prevent=1、避免感染分支杆菌病，卡氏肺囊肿肺炎，巨细胞病毒等。 2、注意锻炼身体，提高免疫力。; cure_way=支气管肺泡灌洗; name=肺泡蛋白质沉积症; cause=病因未明，推测与几方面因素有关：如大量粉尘吸入（铝，二氧化硅等），机体免疫功能下降（尤其婴幼儿），遗传因素，酗酒，微生物…; cure_lasttime=约3个月; cure_department=内科, 呼吸内科; desc=肺泡蛋白质沉积症(简称PAP)，又称Rosen-Castle-man-Liebow综合征，是一种罕见疾病。该病以肺泡和细…; easy_get=—
- 样例 2: cure_prob=75%; prevent=对于急性中毒患者，可以立即脱离现场至空气新鲜处，脱去污染的衣着，并用肥皂水或清水冲洗污染的皮肤。口服中毒者，要给患者洗胃…; cure_way=药物治疗, 支持性治疗; name=苯中毒; cause=吸入苯蒸气或皮肤接触苯而引起的中毒，有急性、慢性之分。急性苯中毒主要对中枢神经系统产生麻醉作用，出现昏迷和肌肉抽搐；高浓…; cure_lasttime=根据不同病情一般为2-4周; cure_department=急诊科; desc=苯(benzene)是从煤焦油分馏及石油裂解所得的一种芳香烃化合物，系无色有芳香气味的油状液体。挥发甚速，易燃易爆。工业…; easy_get=多见于制鞋工人及接触化工染料的工人

### `Drug` — 3828 个节点

| 属性名 | 类型 |
|---|---|
| `name` | `str` |

样例值（截断预览）：

- 样例 1: name=甲钴胺注射液
- 样例 2: name=局方

### `Food` — 4870 个节点

| 属性名 | 类型 |
|---|---|
| `name` | `str` |

样例值（截断预览）：

- 样例 1: name=萝卜糯米粥
- 样例 2: name=炸肉馅白菜盒

### `Producer` — 17201 个节点

| 属性名 | 类型 |
|---|---|
| `name` | `str` |

样例值（截断预览）：

- 样例 1: name=东北制药呋塞米片
- 样例 2: name=江苏远恒红霉素软膏

### `Symptom` — 5998 个节点

| 属性名 | 类型 |
|---|---|
| `name` | `str` |

样例值（截断预览）：

- 样例 1: name=骨软化症骨盆
- 样例 2: name=痛经

## 3. 关系类型、方向与计数

### `acompany_with`

方向组合（起点标签 → 终点标签，按数量降序，最多 20 组）：

| 起点 | 终点 | 关系数 |
|---|---|---|
| `Disease` | `Disease` | 12029 |

关系属性：`name`

样例三元组：

- `Disease`(肺泡蛋白质沉积症) -[:`acompany_with`]-> `Disease`(多重肺部感染)
- `Disease`(苯中毒) -[:`acompany_with`]-> `Disease`(贫血)
- `Disease`(喘息样支气管炎) -[:`acompany_with`]-> `Disease`(支气管哮喘)

### `belongs_to`

方向组合（起点标签 → 终点标签，按数量降序，最多 20 组）：

| 起点 | 终点 | 关系数 |
|---|---|---|
| `Disease` | `Department` | 8807 |

关系属性：`name`

样例三元组：

- `Disease`(肺泡蛋白质沉积症) -[:`belongs_to`]-> `Department`(呼吸内科)
- `Disease`(苯中毒) -[:`belongs_to`]-> `Department`(急诊科)
- `Disease`(喘息样支气管炎) -[:`belongs_to`]-> `Department`(呼吸内科)

### `command_drug`

方向组合（起点标签 → 终点标签，按数量降序，最多 20 组）：

| 起点 | 终点 | 关系数 |
|---|---|---|
| `Disease` | `Drug` | 14649 |

关系属性：`name`

样例三元组：

- `Disease`(苯中毒) -[:`command_drug`]-> `Drug`(十一味金色丸)
- `Disease`(苯中毒) -[:`command_drug`]-> `Drug`(布美他尼片)
- `Disease`(喘息样支气管炎) -[:`command_drug`]-> `Drug`(喷托维林氯化铵糖浆)

### `do_eat`

方向组合（起点标签 → 终点标签，按数量降序，最多 20 组）：

| 起点 | 终点 | 关系数 |
|---|---|---|
| `Disease` | `Food` | 22238 |

关系属性：`name`

样例三元组：

- `Disease`(苯中毒) -[:`do_eat`]-> `Food`(樱桃番茄)
- `Disease`(苯中毒) -[:`do_eat`]-> `Food`(猪肉(瘦))
- `Disease`(苯中毒) -[:`do_eat`]-> `Food`(大豆)

### `drugs_of`

方向组合（起点标签 → 终点标签，按数量降序，最多 20 组）：

| 起点 | 终点 | 关系数 |
|---|---|---|
| `Drug` | `Producer` | 251 |

关系属性：`name`

样例三元组：

- `Drug`(盐酸氨溴索糖浆) -[:`drugs_of`]-> `Producer`(盐酸氨溴索糖浆)
- `Drug`(醋酸氟轻松乳膏) -[:`drugs_of`]-> `Producer`(醋酸氟轻松乳膏)
- `Drug`(小儿脐风散) -[:`drugs_of`]-> `Producer`(小儿脐风散)

### `has_symptom`

方向组合（起点标签 → 终点标签，按数量降序，最多 20 组）：

| 起点 | 终点 | 关系数 |
|---|---|---|
| `Disease` | `Symptom` | 54717 |

关系属性：`name`

样例三元组：

- `Disease`(肺泡蛋白质沉积症) -[:`has_symptom`]-> `Symptom`(呼吸困难)
- `Disease`(肺泡蛋白质沉积症) -[:`has_symptom`]-> `Symptom`(胸痛)
- `Disease`(肺泡蛋白质沉积症) -[:`has_symptom`]-> `Symptom`(紫绀)

### `need_check`

方向组合（起点标签 → 终点标签，按数量降序，最多 20 组）：

| 起点 | 终点 | 关系数 |
|---|---|---|
| `Disease` | `Check` | 39425 |

关系属性：`name`

样例三元组：

- `Disease`(肺泡蛋白质沉积症) -[:`need_check`]-> `Check`(胸部CT检查)
- `Disease`(肺泡蛋白质沉积症) -[:`need_check`]-> `Check`(支气管镜检查)
- `Disease`(肺泡蛋白质沉积症) -[:`need_check`]-> `Check`(肺活检)

### `no_eat`

方向组合（起点标签 → 终点标签，按数量降序，最多 20 组）：

| 起点 | 终点 | 关系数 |
|---|---|---|
| `Disease` | `Food` | 22247 |

关系属性：`name`

样例三元组：

- `Disease`(苯中毒) -[:`no_eat`]-> `Food`(海虾)
- `Disease`(苯中毒) -[:`no_eat`]-> `Food`(辣椒(青、尖))
- `Disease`(苯中毒) -[:`no_eat`]-> `Food`(海参（水浸）)

### `recommand_drug`

方向组合（起点标签 → 终点标签，按数量降序，最多 20 组）：

| 起点 | 终点 | 关系数 |
|---|---|---|
| `Disease` | `Drug` | 59467 |

关系属性：`name`

样例三元组：

- `Disease`(苯中毒) -[:`recommand_drug`]-> `Drug`(注射用呋塞米)
- `Disease`(苯中毒) -[:`recommand_drug`]-> `Drug`(十一味金色丸)
- `Disease`(苯中毒) -[:`recommand_drug`]-> `Drug`(盐酸利多卡因注射液)

### `recommand_eat`

方向组合（起点标签 → 终点标签，按数量降序，最多 20 组）：

| 起点 | 终点 | 关系数 |
|---|---|---|
| `Disease` | `Food` | 40236 |

关系属性：`name`

样例三元组：

- `Disease`(苯中毒) -[:`recommand_eat`]-> `Food`(素炒小白菜)
- `Disease`(苯中毒) -[:`recommand_eat`]-> `Food`(豆腐干炒韭菜)
- `Disease`(苯中毒) -[:`recommand_eat`]-> `Food`(白菜蛋花粥)

## 4. 结论与约束

- 所有查询均通过 `Neo4jReadOnlyClient` 的 `AccessMode.READ` 只读会话执行，
  并在发送前经过写语句黑名单校验；探查未对图谱做任何写入。
- 关系名保留库中原始拼写（含 `acompany_with` / `recommand_*` / `command_drug`），
  S4 按字面使用，不改名、不做拼写纠正。
- 属性与方向以本报告为准；S4 需对 18 类问答逐类用样例问题验证后再定稿 Cypher。

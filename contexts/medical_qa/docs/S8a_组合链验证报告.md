# S8a 组合链（确定性多跳）验证报告

> 状态：已完成（2026-12-04）。上游依据：v4.1 方案（含评审 A1~A5 / B1~B3 / C1~C7 / D1~D2）。
> 范围：**只做链 1/2 + 检测器 + 缺口闸门**；链 3 为 stretch（依赖 `kg_subgraph` 端口），Agent 属 S8b。

## 1. 目标与边界

| 项 | 结论 |
|---|---|
| 新增 Cypher 模板 | **0 条**（`cypher_templates` 有"恰好 18 条"的模块级 raise 守护） |
| 新增 QueryType | **0 个**（domain 契约不变） |
| 新增端口 | **0 个**（复用 `KnowledgeGraphPort` / `SubgraphKnowledgePort`） |
| 接口变更 | **0 处**（`/ask` 契约、响应体 9 字段不变） |
| 行为开关 | `ENABLE_CHAIN_QUERY`（默认 `true`）；关闭时行为与改造前逐字节一致 |

多跳定义（与文档第 15 章一致）：**第二跳的输入来自第一跳的输出**，不是"第一跳失败换方案"。

## 2. 探针数据（`scripts/probe_chain.py`，只读）

| 链 | 实体 | 第一跳 | 第二跳（去重） | 耗时 |
|---|---|---|---|---|
| 疾病→药→其他病 | 感冒 / 高血压 / 糖尿病 | 6 / 6 / 6 | 10 / 9 / 5 | 6~13ms（含适配器开销） |
| 疾病→并发症→症状 | 高血压 / 糖尿病 / 感冒 | **1** / 5 / **1** | 5 / 10 / 5 | 4~9ms |
| 症状→疾病→科室 | 头痛 / 乏力 / 失眠 | 6 / 6 / 6 | 2 / 2 / 2 | 25~35ms |

探针同时发现三个**实现前必须知道**的事实：

1. 模板证据的 `metadata["entity"]` 是**被查询实体**（第二跳即药名），根实体必然出现在
   第二跳结果里（`root_leaked=True`）——不处理就会答"感冒的药还能治感冒"，且
   `evidence_targets_subject` 判否 → 回答被标"依据不足"。
2. 数据脏点：`高血压` 首跳出现单字符 `Ⅰ`（罗马数字），已在中间实体选择时按长度过滤。
3. 并发症数据稀疏（`高血压` 仅 1 条），演示问句据此选定"高血压→并发症→症状"而非糖尿病。

## 3. 实现落点

| 文件 | 内容 |
|---|---|
| `application/chain_rules.py`（新） | 共现检测（`药 + 还能治…`、`并发症 + 症状`、`症状 + 科室`）、多问句降级、`chain:` flag 编解码 |
| `application/chain.py`（新） | 三条链的声明与执行：模板串行 / 子图二跳；`metadata.entity=root`；`score 1.0→0.85`；预算 ≤12 条 |
| `application/evidence_gate.py`（新） | 链半成功的"未收录"话术（**产出文本**，不是只产标记） |
| `application/graph.py` | `understand` 内链检测（`primary_hint` 之后、`detect_aspect` 之前）；`route` 三值条件边；新节点 `chain`；`generate` 闸门；`reliability` 对 `chain_partial` 判 UNSUPPORTED |
| `application/state.py` | `QAState.chain_key`；`QADependencies` 链开关与预算 |
| `config/settings.py` | `enable_chain_query` / `chain_top_n` / `chain_hop1_limit` / `chain_per_mid` / `chain_evidence_max` |
| `composition.py` | 组合根透传（能力 = 配置） |

路由全序（唯一真源 `_route_branch`）：`shortcut(rejected/direct) > chain > retrieve`。

## 4. 三态收敛（这是 A1 硬伤的修法）

| 状态 | 条件 | 输出 |
|---|---|---|
| 正常 | 两跳都有证据 | `generate` 统一生成，`status=ok` |
| 半成功 | 第一跳有、第二跳全空 | `chain_partial` → 确定性"未收录"文本 + `reliability=UNSUPPORTED`，**不写降级原因**（`degraded=false`） |
| 全空 | 第一跳为空 | `EMPTY_RESULT` → 既有 `no_result` 语义，不虚构 |

反例（旧写法）：闸门只返回"跳过 LLM" → `generated_text` 为空 → `FallbackChain.assemble`
走 `Answer.fallback(..., LLM_FAILED)` → `status=fallback`、`degraded=true`，用户看到"服务降级"。

## 5. 验收结果

| 项 | 结果 |
|---|---|
| 全量单测 | **1071 passed**（含新增 26 条：规则 14 / 执行器 8 / 路由 5，其中规则为参数化展开） |
| 离线 eval | **51/51（100%）**，与基线逐条一致（零翻转） |
| ACC 矩阵 | **36/36**，`check_acc --strict` 通过；新增 ACC-036 |
| 真机 · 链 1 | `感冒的常用药，这些药还能治哪些病？` → `ok`，证据 `hops=[1,2,2]`，8.1s |
| 真机 · 链 2 | `高血压的并发症分别有什么症状？` → `insufficient_evidence`（证据覆盖不足，非闸门），`degraded=false` |
| 真机 · 单跳 | `感冒吃什么药？` → `disease_drugs`、31 条证据、无链标记（**零回归**） |

## 6. 已知限制

1. **链 3 未做真机验证**：`kg_subgraph` 端口未注入时整条链不成立（回落既有科室面向），
   真机验证要等默认装配打开 `kg_subgraph`（当前 `enable_subgraph=true` 时会注入，
   但本机演示未覆盖）。
2. **多轮不继承链意图**：`inherit` 只继承 18 类固定意图，链改判为 `OPEN_QUESTION` 后
   "那糖尿病呢"不会自动接班——这是已知限制，不硬修（写进文档而非埋 bug）。
3. 链 2 的证据覆盖容易被 `EvidenceCoverageReliabilityChecker` 判 `UNSUPPORTED`：
   并发症数据稀疏时回答会"讲得比证据多"，状态降为 `insufficient_evidence` 属既有严格口径。

## 7. 回滚

`ENABLE_CHAIN_QUERY=false` → 检测器不注册，路由与检索行为回到 S7 口径；
或 `git revert` 本阶段提交（无数据库/配置副作用）。

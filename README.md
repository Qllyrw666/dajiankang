# 杏林大健康 AI 问答系统

面向大健康领域的智能问答服务：自然语言提问 → 意图识别 → 知识图谱 / 医学文献检索 →
有依据的中文回答，并在依赖故障、空结果、非法输入等情况下给出可识别的状态与提示。

- 需求依据：`docs/01_杏林大健康智能平台需求规格说明书.pdf`
- 开发计划：`docs/开发计划.md`（S0 → S7，每步测试通过后才进入下一步）
- 架构：DDD 限界上下文 + 分层架构（`contexts/medical_qa/`）
- 验收：`eval/ACC验收对照表.md`（ACC-001~035，35/35 通过）
- 语料：**第三方论文 PDF 与由正文切分出的 JSONL 因版权不入库**，见 `data/README.md`；
  本文提到「当前库 25 篇 / 617 chunk」是本机 Milvus 快照（`config/manifest.json`）

## 一、架构与目录

```text
contexts/medical_qa/
├── domain/          # 实体 / 值对象 / 枚举 / 端口 / 业务规则（零外部依赖）
├── application/     # LangGraph 状态图、回答生成、QAService（用例入口）
├── fallback/        # 12.1~12.7 降级链与模板回答
├── infrastructure/  # Neo4j / Milvus / BGE-M3 / DeepSeek / Redis 适配器
├── interfaces/      # FastAPI 路由、Schema、错误映射、限流、依赖注入、应用工厂
└── composition.py   # 组合根：唯一装配点，测试可注入端口替身
```

依赖方向：`interfaces → application → domain`，`infrastructure → domain`（实现端口），
`domain` 不依赖任何框架或外部库。分层方向由测试守护
（`tests/unit/test_s5_layering_and_composition.py`、`test_s6_layering_and_factory.py`）。

核心端口（S1 冻结，后续步骤未改签名）：

| 端口 | 职责 | 实现 |
|---|---|---|
| `KnowledgeGraphPort` | 18 类固定问答（只读 Cypher） | `infrastructure/knowledge_graph.py` |
| `DocumentRetrievalPort` | 文献混合检索（稠密 + BM25 → RRF） | `infrastructure/document_store.py` |
| `LlmPort` | OpenAI 兼容对话 | `infrastructure/llm.py` |
| `CachePort` | 重复问题缓存（key 含 `kb_version`） | `infrastructure/redis_cache.py` |
| `ReliabilityCheckerPort` | 回答依据检查 | `infrastructure/reliability_checker.py` |
| `IntentRecognizerPort` | 低置信度时的 LLM 意图兜底 | `infrastructure/llm_intent.py` |

## 二、运行环境

本机 PATH 上的 `python` 是 WorkBuddy 自带的 3.13，**项目依赖安装在 Python 3.12**，
所有命令必须显式使用 3.12 解释器：

```bash
py -3.12 -m pip install -r requirements.txt
```

外部依赖：

- **Neo4j**：`neo4j://127.0.0.1:7687`，库 `ai0923`（只读账号即可）。
  地址必须写 IPv4 字面量：Windows 上 `localhost` 优先解析 `::1`，驱动要等 IPv6
  连接失败才回落，实测首次建连 **4.1s**（`127.0.0.1` 仅 0.014s）
- **Milvus Lite**：本地目录 `milvus_medical.db`（无需独立服务）
- **BGE-M3**：本地模型目录 `models/bge-m3`
- **Redis**：可选；本机无服务时自动降级，不影响问答（12.4）
- **DeepSeek**：`LLM_API_KEY` 必填，否则回答生成与意图兜底不可用（会走模板降级）

### IDE 类型检查（可选，不影响运行）

依赖装在全局 Python 3.12，而 pyright/basedpyright 不读取 `--system-site-packages`
继承的全局包，会导致 IDE 把 `pytest` / `redis` / `neo4j` 等全部报成「无法解析导入」。
项目根目录的 `pyrightconfig.json` 已按 `basic` 模式配置，配合一次性的本地环境：

```powershell
powershell -ExecutionPolicy Bypass -File scripts/setup_dev_env.ps1
```

脚本会创建 `.venv`（继承全局依赖，不重复下载）和 `.python-deps` 目录联接，
两者均被 `.gitignore` 排除。配好后 IDE 诊断应为 **0 error / 0 warning**；
日常运行仍使用 `py -3.12`，不依赖 `.venv`。

## 三、配置

复制 `.env.example` → `.env`（已在 `.gitignore` 中排除），按需填写：

| 变量 | 说明 | 默认 |
|---|---|---|
| `LLM_API_BASE` | OpenAI 兼容地址 | `https://api.deepseek.com` |
| `LLM_API_KEY` | DeepSeek Key（`SecretStr`，日志脱敏） | 空 |
| `LLM_MODEL` | 模型名（`deepseek-chat` 即将弃用，基线用 `deepseek-flash`） | `deepseek-flash` |
| `NEO4J_URI` / `NEO4J_USERNAME` / `NEO4J_PASSWORD` | 图谱连接（勿写 `localhost`，见上） | `neo4j://127.0.0.1:7687` |
| `NEO4J_DATABASE` | 数据库名 | `ai0923` |
| `MILVUS_DB_PATH` / `MILVUS_COLLECTION` | 本地向量库 | `milvus_medical.db` |
| `EMBEDDING_MODEL_PATH` / `EMBEDDING_DEVICE` | BGE-M3 路径与设备 | `models/bge-m3` / `cpu` |
| `REDIS_HOST/PORT/DB/PASSWORD` | 缓存（可选） | `127.0.0.1:6379` |
| `LLM_ENABLE_THINKING` | 是否让模型产出 reasoning token。`deepseek-flash` 默认会产出（占 completion 30~50% 且计入 `max_tokens`），关掉后同样 prompt 输出一致、生成快 25~40% | `false` |
| `LLM_MAX_TOKENS` | 生成 token 上限（关思考后 450 字约 270~350 token） | `512` |
| `LLM_INTENT_MAX_TOKENS` / `LLM_INTENT_TIMEOUT_SECONDS` | 意图分类专用通道：小预算 + 短超时，不拖住整条问答 | `64` / `2.0` |
| `ANSWER_MAX_CHARS` | 回答字数硬上限（prompt 同口径 + 生成后按句截断） | `450` |
| `EVIDENCE_CHAR_BUDGET` / `EVIDENCE_MAX_ITEM_CHARS` | 证据 prompt 预算（`fact_block` 计入同一预算） | `3500` / `400` |
| `WARMUP_ON_STARTUP` | 启动后台预热（BGE-M3 + Milvus + BM25 + 实体名称表 + LLM 主客户端连接） | `false` |
| `WARMUP_WAIT_SECONDS` | 预热未完成时 `/ask` 最多等待；期间文献检索跳过、只答图谱 | `1.5` |
| `MILVUS_SEARCH_TIMEOUT_SECONDS` | 向量检索源头超时（卡住时快速降级） | `2.0` |
| `MAX_QUESTION_LENGTH` | 问题长度上限 | `200` |
| `HEALTH_PING_TIMEOUT_SECONDS` / `HEALTH_LLM_PING_TIMEOUT_SECONDS` / `HEALTH_TOTAL_TIMEOUT_SECONDS` | `/api/v1/health` 每依赖预算、LLM ping 专用超时、整体兜底 | `2.0` / `3.0` / `5.0` |
| `HEALTH_DISCLAIMER` | 健康咨询边界提示 | 内置文案 |
| `config/manifest.json` | 知识库版本标识（`kb_version`） | 入库时生成 |

密钥一律以 `SecretStr` 保存，日志经 `SecretRedactingFilter` 脱敏，接口不返回内部错误与配置。

## 四、启动与接口

```bash
py -3.12 main.py                                        # 127.0.0.1:8000
py -3.12 -m uvicorn main:app --host 127.0.0.1 --port 8000
```

开发期一条命令同时起前后端（Ctrl+C 一并停止；前端 5173，`/api` 自动代理到 8000）：

```bash
py -3.12 main.py --dev            # 加 --mock 走前端 Mock；--open 就绪后开浏览器；--dry-run 只打印命令
```

> **必须用 Python 3.12**。本机 `py` 默认指向 3.14（未安装项目依赖），直接 `py main.py`
> 会报 `ModuleNotFoundError: pydantic_settings`。`main.py` 已内置版本守卫，用错解释器时
> 会直接给出正确启动方式；也可改用 `.venv\Scripts\python.exe main.py`。

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/api/v1/ask` | 问题 → 回答 + 状态 + 提示 + 依据摘要；`?include_evidence=1` 额外返回可读依据片段 |
| `GET` | `/api/v1/meta` | 只读元数据：22 类问题 / 4 种来源 / 4 级可靠度的中文标签、长度上限、免责声明 |
| `GET` | `/api/v1/health` | 依赖健康检查（`ok` / `degraded` / `unavailable`） |
| `GET` | `/health` | 轻量存活探针（不查依赖、不加载模型） |

### 响应耗时（本机实测，`deepseek-flash`）

2026-12-05 批次（关思考 + 450 字硬约束 + 意图瘦身 + 预热扩展），10 题热态：
`P50 1.99s / P95 3.44s`，答案 447~500 字。

| 场景 | 上一轮基线（12-04） | 现在 |
|---|---|---|
| 热进程新问题（固定类 / 面向类） | 7.3~9.2s | **1.7~2.7s** |
| 开放式（KG + 文献） | 9.8s | **1.8~2.6s** |
| 规则零关键词（需意图兜底） | 9.2s | **3.4s** |
| 重启后首问（预热窗口） | 9.7s | **3.45s** |
| 重复问题（同问同版本） | 28~49ms | **27~43ms**（进程内一级缓存） |
| 简单问题直答 | 0.05s | **0.03~0.06s** |

分段耗时可在 dev 下用 `?include_trace=1` 看 `Server-Timing` 响应头，或 grep 日志里的
`elapsed=%.2fs chars=... stages=guard=..,retrieve=..,generate=..`。

来源：① Neo4j 地址改 IPv4 字面量（`localhost` 在 Windows 下优先解析 `::1`，首连 4.1s）；
② 缓存分层（L1 进程内 + Redis 熔断，去掉每次 0.42s 空等）；③ 可选启动预热。
复盘见 `contexts/medical_qa/docs/性能优化报告.md`。

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/ask \
  -H "Content-Type: application/json" \
  -d '{"question":"难产有哪些症状？"}'
```

响应字段固定（内容随知识库变化）：

```json
{
  "answer": "资料显示：难产常见症状包括……\n\n提示：……\n\n本回答仅为大健康信息参考，不构成诊断或治疗方案……",
  "status": "ok",
  "reliability": "supported",
  "notices": [],
  "query_type": "disease_symptoms",
  "evidence_count": 3,
  "sources": ["knowledge_graph"],
  "degraded": false,
  "request_id": "3f1c9a2b7d4e4c8f"
}
```

`status` 取值：`ok` / `insufficient_evidence` / `no_result` / `fallback` /
`service_unavailable` / `rejected`。上述业务结果中，**有回答内容的（前四种）统一返回 200**，
以完整保留「回答内容 / 状态 / 提示」；只有拒绝与整体不可用走语义化错误码：

> `evidence` 是**可选增量字段**：仅当请求带 `?include_evidence=1` 时出现
> （最多 8 条、每条摘录 ≤200 字，已剥离 `locator` 与目录路径）。
> 默认序列化会整体省略该键，既有 9 字段契约不变（`tests/unit/test_p1_meta_and_evidence.py` 锁定）。

| 场景 | HTTP | 响应体 |
|---|---|---|
| `rejected`（非法查询） | 400 | `ErrorResponse(QUERY_REJECTED)` |
| 请求校验失败（空 / 超长 / 类型错） | 400 | `ErrorResponse(INVALID_REQUEST)` |
| 限流 | 429 | `ErrorResponse(RATE_LIMITED)`（带 `Retry-After`） |
| 路径 / 方法错误 | 404 / 405 | `ErrorResponse` |
| 服务整体不可用 | 503 | `ErrorResponse(SERVICE_UNAVAILABLE)`，通用文案 |
| 处理超时 | 504 | `ErrorResponse(GATEWAY_TIMEOUT)`，通用文案 |
| 未捕获异常 | 500 | `ErrorResponse(INTERNAL_ERROR)`，通用文案 |

所有错误体严格三字段 `code` / `message` / `request_id`；5xx 只给固定通用文案，
不回显堆栈、异常文本、查询语句、模块名或连接串。

```bash
curl -s http://127.0.0.1:8000/api/v1/health
# {"status":"degraded","service":"杏林大健康 AI 问答系统","env":"dev",
#  "dependencies":{"knowledge_graph":true,"documents":true,"llm":true,"cache":false},
#  "request_id":"..."}
```

### 部署与探针口径（重要）

- **存活（liveness）探针用 `GET /health`**：不查依赖、不加载模型，毫秒级返回；
  `GET /api/v1/health` 只作**就绪 / 观测**，会真实探测四个依赖（每项预算 2s、
  LLM ping 专用 3s、整体兜底 5s）。
- **本机无 Redis 时 `cache=false` + 整体 `degraded` 是常态**，探针不得把 `degraded`
  当失败；只有依赖明细里关键项持续为 `false` 才应摘除。
- **预热是后台线程**：`WARMUP_ON_STARTUP=true` 时端口先监听、随后加载 BGE-M3
  （约 20~25s、+2.5GB 内存）。就绪判定应等预热完成，或让首个文献请求容忍一次重试
  ——预热完成前的首批开放式请求仍可能较慢。
- **health 偶发单项 `false` 属并发探测竞态**（同一依赖上一轮探测未结束时本轮直接判
  不可用），连续多次失败才应触发摘除。

## 五、知识库入库

```bash
py -3.12 scripts/ingest.py            # 默认 5 篇样本
py -3.12 scripts/ingest.py --all      # 全量（按内容去重）
py -3.12 scripts/ingest.py --all --dry-run
```

入库完成后写 `config/manifest.json`：`kb_version`、文档数、chunk 数、库当前状态
（`store_document_count` / `store_chunk_count`）。`kb_version` 同时是缓存 key 的失效依据，
版本变更即自然失效。当前正式库：**25 篇 / 617 chunk**，`kb_version=05a3b0726ef2866c`。

> 计数口径：25 篇 = 26 个 PDF 按内容去重后（1 篇重复已跳过）；617 chunk = **正文清洗后**
> 重建入库的实际行数（已与 Milvus 段文件逐篇核对）。清洗前的一次入库批次为 1230 chunk，
> `eval/reports/`、`audit/out/`、`contexts/medical_qa/docs/` 下的历史报告记录的是那个批次，
> 属当时状态快照，不再改写。语料本身不入库，见 `data/README.md`。

## 六、测试与评估

```bash
py -3.12 -m pytest -q                  # 全量（665 项）
py -3.12 -m pytest -q -m unit          # 单元（不依赖外部服务）
py -3.12 -m pytest -q -m integration   # 集成（真实 Neo4j / Milvus / BGE-M3）
py -3.12 -m pytest -q -m e2e           # 接口端到端（TestClient）
```

分层：`unit`（纯内存 / 本地文件）、`integration`（真实依赖）、`e2e`（ASGI 接口）、
`slow`（模型加载）。全量回归 **665 passed / 0 SKIP**（unit 530 / e2e 26 / integration 109）。

> 时点注记（2026-12-05，管理后台 A0/A1 起）：上面的 665 / 530 / 26 / 109 是更早时点的历史数字；
> 当前冻结基线以 `tests/baseline.json` 为准（A0 前 1156 passed，A0 后 1259 passed，D3 关闭后 1283 passed，
> A1 后 **1371 passed / 0 failed / 0 skipped / 0 deselected**；前端 `typecheck` 通过 + vitest 2 files / 40 tests），
> commit `f89387f`，Gate 口径为「基线只增不减、新增失败 = 0」。

验收与评估：

```bash
py -3.12 eval/run_eval.py              # 离线门禁：36 条用例 + 15 条横向 smoke
py -3.12 eval/check_acc.py --strict    # ACC-001~035 矩阵校验 + 生成对照表
py -3.12 eval/run_online_smoke.py      # 真实黄金路径冒烟（1 条，LLM 调用 ≤2 次）
```

- 离线评估全部使用确定性替身（FakeLLM / 桩图谱 / 桩文献 / 内存缓存），不访问外部服务，
  验证的是路由、来源选择、状态机、降级链、安全拦截与信息不泄露；
- 在线冒烟需要 `LLM_API_KEY`，未配置时 **SKIP（退出码 2）且不计为通过**，
  不进 pytest 全量回归，适合发布前 / nightly 手动执行；
- 其他脚本：`scripts/s5_llm_smoke.py`（S5 两次真实调用冒烟）、
  `scripts/s6_uvicorn_smoke.py`（真实端口 10 项检查）、
  `scripts/check_graph_catalog.py`（关系目录 vs 线上图谱 schema 漂移自检，只读）。

### v6 面向检索与依据守卫（2026-12-04）

新增「实体 + 关系」定向问答：科室 / 药品 / 检查 / 饮食 / 并发症 / 厂商按**面向**只取该信息面，
证据不覆盖所问面向时**不调 LLM**，直接说「未收录」（详见
`contexts/medical_qa/docs/v6_面向检索与依据守卫.md`）。

- 关系语义收敛到 `contexts/medical_qa/domain/relations.py`（唯一真源，其余表派生）；
- 科室双通道：属性 `cure_department`（分诊口径）+ 关系 `belongs_to`（图谱科室），分组展示不并集；
- 反向列表一条 Cypher 拿总数与首页，产出计数证据（`心内科 关联疾病 共 328 项`）；
- 证据守卫：数值（全局）+ 面向目标名称（定向），**剪句**而非重写；
- 缓存版本改为 `hash(回答 prompt + 意图 prompt + 检索版本 + 守卫版本)`，
  只改意图/校验也会失效；
- `drugs_of` 标为数据缺口，**不生成任何模板**（库内 251 条边两端同名）。

已知限制（同文档 §9）：厂商仍不可答、"内科检查有哪些"这类非主语科室说法不定向、
可靠性等级口径未改、多轮不继承面向。

## 七、验收状态

- [x] **S0** 基线：依赖、配置脱敏、日志、pytest、最小 `/health`
- [x] **S1** 领域层：18 类意图、值对象、端口、规则与安全拦截
- [x] **S2** 基础设施：Neo4j schema 探查、Milvus、BGE-M3、DeepSeek 连通
- [x] **S3** 文献入库：PDF → 切分 → 向量化 → 混合检索（RRF）、`kb_version`
- [x] **S4** 图谱问答：18 类只读参数化 Cypher、实体解析，18/18 真实通过、零写入
- [x] **S5** 应用编排：LangGraph 状态图、降级链、Redis 缓存、依据检查
- [x] **S6** 接口层：`/api/v1/ask`、`/api/v1/health`、统一错误映射、轻量限流
- [x] **S7** 验收与评估：36 条用例 + 15 条 smoke、ACC 35/35、README 与跨步骤回归

**已知缺口与限制**（详见 `contexts/medical_qa/docs/S7_验收与评估报告.md`）：

1. **14.6.2 药品生产厂商**：图谱无真实厂商映射，按方案 A 登记为数据缺口，未改图谱；
2. **FR-029 并发同问去重**：按裁决仅保留接口占位，未实现 SETNX / 锁；
3. **限流为单机进程内**固定窗口（默认 60 次 / 60 秒），多 worker 不共享；
4. **未实现鉴权**：13.4 明确当前版本不要求完整访问控制；接口按内网 / 网关前置部署；
5. **S3 遗留 4 个 P2** 与口语化检索调优未做；
6. **本机无 Redis 服务**：缓存自动降级（已关闭 redis-py 默认重试，单次缓存操作 1s 内失败，
   不再拖慢问答），生产需在 `.env` 填 `REDIS_*`。
7. **运行期修复记录**：见 `contexts/medical_qa/docs/运行问题修复报告.md`
   （Redis 重试致 504、中文破坏性查询漏拦截、寒暄直答被 LLM 改写）。
8. **Milvus Lite 单进程独占 DB 文件**：服务运行时会锁住 `milvus_medical.db`，
   跑集成/端到端测试前需先停服务，否则相关用例报 `DataDirLockedError`。

## 八、文档索引

| 文档 | 内容 |
|---|---|
| `docs/开发计划.md` | 分步计划、每步边界与进度 |
| `contexts/medical_qa/docs/图谱Schema.md` | Neo4j 标签 / 关系 / 属性实测 |
| `contexts/medical_qa/docs/图谱关系映射表.md` | 18 类问答 → 关系的确认版映射 |
| `contexts/medical_qa/docs/Cypher模板.md` | 18 条只读参数化模板与三条规则 |
| `contexts/medical_qa/docs/S3_文献入库与混合检索验证报告.md` | 入库与检索验证 |
| `contexts/medical_qa/docs/S4_图谱问答验证报告.md` | 18/18 类实证与零写入 |
| `contexts/medical_qa/docs/S5_应用编排设计.md` | 状态图、降级链、缓存设计 |
| `contexts/medical_qa/docs/S6_接口层验证报告.md` | 状态码策略、错误契约、E2E |
| `contexts/medical_qa/docs/S7_验收与评估报告.md` | ACC 对照、评估结果、缺口 |
| `contexts/medical_qa/docs/v6_面向检索与依据守卫.md` | 面向检索、依据闸门与守卫、关系目录、验收与限制 |
| `contexts/medical_qa/docs/运行问题修复报告.md` | 真实环境跑通记录：3 个运行缺陷 + 弃用用法整改 |
| `eval/ACC验收对照表.md` | 35 条验收项与证据索引（脚本生成） |
| `frontend/README.md` | 员工端前端：启动、Mock/真实模式、已实现能力与已知限制 |

## 九、许可

本项目**代码与文档**采用 [MIT License](LICENSE)。

**不含**第三方文献语料：`data/` 下的论文 PDF 及其全文切片属期刊/出版社版权作品，
不随仓库发布（见 `data/README.md`）。自带语料复现检索链路时，请自行确认授权。

医疗内容仅用于技术演示，**不构成诊疗建议**。

# 阶段一 · 环境确认

采集时间：2026-12-03T16:56:05
项目根：`D:\大健康`

## 1. 解释器与依赖

| 项 | 值 |
|---|---|
| Python | `3.12.10 (tags/v3.12.10:0cc8128, Apr  8 2025, 12:21:36) [MSC v.1943 64 bit (AMD64)]` |
| neo4j driver | 6.4.1 |
| pymilvus | 3.0.3 |
| langgraph | ? |

## 2. Neo4j（只读）

| 项 | 值 | 证据 |
|---|---|---|
| URI | `neo4j://127.0.0.1:7687` | `config/settings.py` 默认 + 环境变量 |
| database | `ai0923` | `Neo4jReadOnlyClient.database` |
| ping | **True** | 首次建连 8.4 ms |
| 节点数 | **44112** | `MATCH (n) RETURN count(n) AS c` |
| 关系数 | **274066** | `MATCH ()-[r]->() RETURN count(r) AS c` |
| 标签数 | 7 | `CALL db.labels() YIELD label RETURN label` |
| 标签清单 | Check, Department, Disease, Drug, Food, Producer, Symptom | 同上 |

## 3. Milvus Lite

原始库：`D:\大健康\milvus_medical.db`

> 该目录被 `127.0.0.1:8000` 上运行中的问答服务独占（Milvus Lite 单进程锁，
> 直接打开报 `DataDirLockedError`）。审计全程对**目录快照**
> `D:\大健康\audit\milvus_snapshot.db` 做只读查询，原库仅做字节指纹比对（见 P0-6）。

| 项 | 值 | 证据 |
|---|---|---|
| 集合 | `medical_documents` | `has_collection()` = True |
| 行数 | **1230** | `get_collection_stats().row_count` |
| 原始目录文件数 | 6 | 递归遍历 + sha256 |
| 原始目录字节数 | 7557736 | 同上 |
| 原始目录指纹 | `6d266f706f5682a8e157480b3fe583b9…` | 文件清单聚合 sha256 |

## 4. manifest 与库核对

| 项 | manifest | 实际 | 一致 |
|---|---|---|---|
| kb_version | `05a3b0726ef2866c` | — | — |
| 文档数 | 25 | 25（store 记录） | True |
| chunk 数 | 1230 | **1230**（Milvus 实测） | **True** |
| documents[] 累加 | 1230 | 条目数 25 | True |

分块参数：chunk_size=500，overlap=80，
embedding=`D:\大健康\models\bge-m3`，检索= `{"dense": "bge-m3", "sparse": "bm25(app-layer)", "fusion": "rrf", "rrf_k": 60, "top_k": 5}`

## 5. 依赖健康

### 5.1 进程内（真实适配器）

审计进程用 `build_service()` 装配真实适配器：Neo4j 已连通（上表），Milvus 用快照，
BGE-M3 本地模型目录 `models/bge-m3` 存在（pytorch_model.bin 2.27GB）。

### 5.2 HTTP（127.0.0.1:8000，已在运行）

```json
{
  "status": "degraded",
  "service": "杏林大健康 AI 问答系统",
  "env": "dev",
  "dependencies": {
    "knowledge_graph": true,
    "documents": true,
    "llm": true,
    "cache": false
  },
  "request_id": "6e2ba65cf61c49c1a9d99550dc7fc995"
}
```

依赖明细：{"knowledge_graph": true, "documents": true, "llm": true, "cache": false}
（`cache=false` 为本机无 Redis 的已知常态，见 README「部署与探针口径」。）

## 6. LLM 预算

| 项 | 值 |
|---|---|
| api_base | `https://api.deepseek.com` |
| model | `deepseek-flash` |
| API Key 已配置 | **True**（长度 35，不落明文） |
| 计划 | 全量 80+ 用例用 FakeLLM；真实 LLM 仅 10 次抽检 |

## 7. 检索/召回开关（组合根生效值）

```json
{
  "enable_subgraph": true,
  "enable_doc_multi_query": false,
  "retrieval_top_k": 5,
  "kg_limit": 10,
  "subgraph_limit": 40,
  "retrieval_budget_seconds": 2.5,
  "llm_confidence_threshold": 0.7
}
```

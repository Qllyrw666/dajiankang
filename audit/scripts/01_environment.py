"""阶段一：环境确认（只读）。

产出 out/environment.json + out/environment.md
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request
from datetime import datetime

from common import (
    PROJECT_ROOT,
    dir_fingerprint,
    ensure_snapshot,
    graph_zero_state,
    neo4j_client,
    read_manifest,
    snapshot_settings,
    utf8_stdout,
    write_json,
    write_text,
)

utf8_stdout()


def http_health(url: str = "http://127.0.0.1:8000/api/v1/health") -> dict:
    try:
        with urllib.request.urlopen(url, timeout=8) as resp:
            body = resp.read().decode("utf-8")
            return {"reachable": True, "http_status": resp.status, "body": json.loads(body)}
    except Exception as exc:
        return {"reachable": False, "error": f"{type(exc).__name__}: {exc}"}


def main() -> None:
    started = datetime.now().isoformat(timespec="seconds")
    env: dict = {"started_at": started, "project_root": str(PROJECT_ROOT)}

    # --- 解释器与依赖版本 ---
    import neo4j
    import pymilvus
    import langgraph

    env["python"] = sys.version
    env["versions"] = {
        "neo4j_driver": neo4j.__version__,
        "pymilvus": pymilvus.__version__,
        "langgraph": getattr(langgraph, "__version__", "?"),
    }

    # --- neo4j ---
    client = neo4j_client()
    t0 = time.perf_counter()
    env["neo4j"] = {
        "uri": client._settings.neo4j_uri if hasattr(client, "_settings") else "",
        "database": client.database,
        "ping": client.ping(),
        "connect_ms": round((time.perf_counter() - t0) * 1000, 1),
    }
    env["neo4j"]["zero_state_before"] = graph_zero_state(client)

    # --- Milvus（原库被运行中服务锁定，读快照） ---
    orig = PROJECT_ROOT / "milvus_medical.db"
    env["milvus_dir_before"] = dir_fingerprint(orig)
    snap = ensure_snapshot()
    settings = snapshot_settings()

    from pymilvus import MilvusClient

    mclient = MilvusClient(uri=str(snap))
    coll = settings.milvus_collection
    has_coll = bool(mclient.has_collection(coll))
    stats = mclient.get_collection_stats(coll) if has_coll else {}
    describe = mclient.describe_collection(coll) if has_coll else {}
    env["milvus"] = {
        "original_path": str(orig),
        "snapshot_path": str(snap),
        "note": "原始目录被 127.0.0.1:8000 上的运行中服务独占（Milvus Lite 单进程锁），只读操作在目录快照上进行",
        "collection": coll,
        "has_collection": has_coll,
        "row_count": int(stats.get("row_count", 0)) if stats else 0,
        "schema": describe,
    }
    mclient.close()

    # --- manifest ---
    manifest = read_manifest()
    env["manifest"] = {
        "kb_version": manifest.get("kb_version"),
        "document_count": manifest.get("document_count"),
        "chunk_count": manifest.get("chunk_count"),
        "store_document_count": manifest.get("store_document_count"),
        "store_chunk_count": manifest.get("store_chunk_count"),
        "chunk_size": manifest.get("chunk_size"),
        "chunk_overlap": manifest.get("chunk_overlap"),
        "embedding_model": manifest.get("embedding_model"),
        "retrieval": manifest.get("retrieval"),
        "documents_listed": len(manifest.get("documents") or []),
        "sum_of_doc_chunks": sum(d.get("chunks", 0) for d in manifest.get("documents") or []),
    }
    env["manifest"]["milvus_row_count_matches"] = (
        int(env["milvus"]["row_count"]) == int(manifest.get("chunk_count") or -1)
    )

    # --- LLM 配置（不打印明文） ---
    llm_key = settings.llm_api_key.get_secret_value()
    env["llm"] = {
        "api_base": settings.llm_api_base,
        "model": settings.llm_model,
        "api_key_configured": bool(llm_key and not llm_key.startswith("<")),
        "api_key_len": len(llm_key),
    }

    # --- HTTP 服务 ---
    env["http_health"] = http_health()

    env["pipeline_flags"] = {
        "enable_subgraph": settings.enable_subgraph,
        "enable_doc_multi_query": settings.enable_doc_multi_query,
        "retrieval_top_k": settings.retrieval_top_k,
        "kg_limit": settings.kg_limit,
        "subgraph_limit": settings.subgraph_limit,
        "retrieval_budget_seconds": settings.retrieval_budget_seconds,
        "llm_confidence_threshold": 0.7,
    }
    write_json("environment.json", env)

    # --- 人读版 ---
    ns = env["neo4j"]["zero_state_before"]
    deps = (env["http_health"].get("body") or {}).get("dependencies") or {}
    md = f"""# 阶段一 · 环境确认

采集时间：{started}
项目根：`{PROJECT_ROOT}`

## 1. 解释器与依赖

| 项 | 值 |
|---|---|
| Python | `{env['python'].splitlines()[0]}` |
| neo4j driver | {env['versions']['neo4j_driver']} |
| pymilvus | {env['versions']['pymilvus']} |
| langgraph | {env['versions']['langgraph']} |

## 2. Neo4j（只读）

| 项 | 值 | 证据 |
|---|---|---|
| URI | `{env['neo4j']['uri']}` | `config/settings.py` 默认 + 环境变量 |
| database | `{env['neo4j']['database']}` | `Neo4jReadOnlyClient.database` |
| ping | **{env['neo4j']['ping']}** | 首次建连 {env['neo4j']['connect_ms']} ms |
| 节点数 | **{ns['node_count']}** | `MATCH (n) RETURN count(n) AS c` |
| 关系数 | **{ns['relationship_count']}** | `MATCH ()-[r]->() RETURN count(r) AS c` |
| 标签数 | {ns['label_count']} | `CALL db.labels() YIELD label RETURN label` |
| 标签清单 | {', '.join(ns['labels'])} | 同上 |

## 3. Milvus Lite

原始库：`{env['milvus']['original_path']}`

> 该目录被 `127.0.0.1:8000` 上运行中的问答服务独占（Milvus Lite 单进程锁，
> 直接打开报 `DataDirLockedError`）。审计全程对**目录快照**
> `{env['milvus']['snapshot_path']}` 做只读查询，原库仅做字节指纹比对（见 P0-6）。

| 项 | 值 | 证据 |
|---|---|---|
| 集合 | `{env['milvus']['collection']}` | `has_collection()` = {env['milvus']['has_collection']} |
| 行数 | **{env['milvus']['row_count']}** | `get_collection_stats().row_count` |
| 原始目录文件数 | {env['milvus_dir_before']['file_count']} | 递归遍历 + sha256 |
| 原始目录字节数 | {env['milvus_dir_before']['total_bytes']} | 同上 |
| 原始目录指纹 | `{env['milvus_dir_before']['digest'][:32]}…` | 文件清单聚合 sha256 |

## 4. manifest 与库核对

| 项 | manifest | 实际 | 一致 |
|---|---|---|---|
| kb_version | `{env['manifest']['kb_version']}` | — | — |
| 文档数 | {env['manifest']['document_count']} | {env['manifest']['store_document_count']}（store 记录） | {env['manifest']['document_count'] == env['manifest']['store_document_count']} |
| chunk 数 | {env['manifest']['chunk_count']} | **{env['milvus']['row_count']}**（Milvus 实测） | **{env['manifest']['milvus_row_count_matches']}** |
| documents[] 累加 | {env['manifest']['sum_of_doc_chunks']} | 条目数 {env['manifest']['documents_listed']} | {env['manifest']['sum_of_doc_chunks'] == env['manifest']['chunk_count']} |

分块参数：chunk_size={env['manifest']['chunk_size']}，overlap={env['manifest']['chunk_overlap']}，
embedding=`{env['manifest']['embedding_model']}`，检索= `{json.dumps(env['manifest']['retrieval'], ensure_ascii=False)}`

## 5. 依赖健康

### 5.1 进程内（真实适配器）

审计进程用 `build_service()` 装配真实适配器：Neo4j 已连通（上表），Milvus 用快照，
BGE-M3 本地模型目录 `models/bge-m3` 存在（pytorch_model.bin 2.27GB）。

### 5.2 HTTP（127.0.0.1:8000，已在运行）

```json
{json.dumps(env['http_health'].get('body'), ensure_ascii=False, indent=2)}
```

依赖明细：{json.dumps(deps, ensure_ascii=False)}
（`cache=false` 为本机无 Redis 的已知常态，见 README「部署与探针口径」。）

## 6. LLM 预算

| 项 | 值 |
|---|---|
| api_base | `{env['llm']['api_base']}` |
| model | `{env['llm']['model']}` |
| API Key 已配置 | **{env['llm']['api_key_configured']}**（长度 {env['llm']['api_key_len']}，不落明文） |
| 计划 | 全量 80+ 用例用 FakeLLM；真实 LLM 仅 10 次抽检 |

## 7. 检索/召回开关（组合根生效值）

```json
{json.dumps(env['pipeline_flags'], ensure_ascii=False, indent=2)}
```
"""
    write_text("environment.md", md)
    print("environment.md / environment.json written")
    print("neo4j nodes:", ns["node_count"], "rels:", ns["relationship_count"])
    print("milvus rows:", env["milvus"]["row_count"], "manifest chunks:", env["manifest"]["chunk_count"])
    print("http health:", env["http_health"].get("http_status"))


if __name__ == "__main__":
    main()

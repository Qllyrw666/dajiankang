# -*- coding: utf-8 -*-
"""把清洗后的 知识库_chunks.jsonl 重置导入 Milvus Lite，并保持旧库 schema 不变。

用法：
    # 预检：只解析 jsonl、校验长度与映射，不连库、不加载模型
    python scripts/import_to_milvus_lite.py data/知识库_chunks.jsonl milvus_medical.db --dry-run

    # 正式重置导入（自动整目录备份 .db → 校验旧维度 → drop → 同名重建 → 导入 → 验收）
    python scripts/import_to_milvus_lite.py data/知识库_chunks.jsonl milvus_medical.db --reset

为什么不能直接沿用 jsonl 字段建表：
- 旧集合 medical_documents 的字段是固定的
  id(VARCHAR64,PK) / content(VARCHAR8192) / source_name(VARCHAR512) /
  page(INT64) / chunk_id(INT64) / vector(FLOAT_VECTOR,1024)，enable_dynamic_field=True；
- 下游 MilvusLiteStore / DocumentStore 会对 page、chunk_id 做 int()，
  也会按 source_name 过滤、按 id 游标翻页；字段名或类型一变，S5 检索与 BM25 直接坏；
- jsonl 的 chunk_id 最长 67 字符，超过主键 64，不能直接当主键。
所以这里按旧 schema 写死，再加一层显式字段映射，其余元数据走动态字段。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import time

from pymilvus import DataType, MilvusClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

try:  # Windows 控制台中文输出
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
RESET = "--reset" in sys.argv
DRY_RUN = "--dry-run" in sys.argv

JSONL = ARGS[0] if len(ARGS) > 0 else os.path.join(ROOT, "data", "知识库_chunks.jsonl")
DB = ARGS[1] if len(ARGS) > 1 else os.path.join(ROOT, "milvus_medical.db")

# ---- 与旧库完全对齐的参数 -------------------------------------------------
COLLECTION = "medical_documents"
EMBED_MODEL = os.path.join(ROOT, "models", "bge-m3")  # 本地目录，禁止联网下载
DIM = 1024
VECTOR_FIELD = "vector"

CONTENT_MAX = 8192
SOURCE_MAX = 512
ID_MAX = 64

# jsonl → 动态字段（不进 schema，靠 enable_dynamic_field=True 共存）
DYNAMIC_FIELDS = (
    "doc_id", "title", "journal", "year", "volume", "issue", "pages",
    "doi", "article_id", "doc_type", "section_path", "chunk_type",
    "quality_flag", "lang",
)


def log(msg: str) -> None:
    print(msg, flush=True)


def load_rows(path: str) -> list[dict]:
    rows: list[dict] = []
    with open(path, encoding="utf-8") as fp:
        for lineno, line in enumerate(fp, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise SystemExit(f"第 {lineno} 行不是合法 JSON：{exc}") from None
    if not rows:
        raise SystemExit(f"{path} 里没有数据")
    return rows


def _chunk_seq(chunk_id: str, fallback: int) -> int:
    m = re.search(r"(\d+)$", chunk_id)
    return int(m.group(1)) if m else fallback


def to_record(row: dict, index: int) -> dict:
    """把一条 jsonl 映射成旧 schema 记录（+动态字段）。"""
    cid = str(row.get("chunk_id") or "").strip()
    text = str(row.get("text") or "")
    if not cid:
        raise SystemExit(f"第 {index} 条缺少 chunk_id")
    if not text:
        raise SystemExit(f"chunk_id={cid} 的 text 为空")
    if len(text) > CONTENT_MAX:
        raise SystemExit(f"chunk_id={cid} 文本 {len(text)} 字，超过 content 上限 {CONTENT_MAX}")

    doc_id = str(row.get("doc_id") or "").strip()
    source = doc_id if doc_id.lower().endswith(".pdf") else (doc_id + ".pdf" if doc_id else "")
    if not source:
        raise SystemExit(f"chunk_id={cid} 缺少 doc_id，无法生成 source_name")
    if len(source) > SOURCE_MAX:
        raise SystemExit(f"source_name 过长（{len(source)}）：{source}")

    record = {
        "id": "chk_" + hashlib.md5(cid.encode("utf-8")).hexdigest(),
        "content": text,
        "source_name": source,
        "page": 0,  # jsonl 无页码，保留列占位，下游 locator 仍可用
        "chunk_id": _chunk_seq(cid, index),
    }
    if len(record["id"]) > ID_MAX:
        raise SystemExit(f"主键过长：{record['id']}")

    for name in DYNAMIC_FIELDS:
        value = row.get(name)
        if value is None or value == "":
            continue
        record[name] = str(value)
    record["char_count"] = int(row.get("char_count") or len(text))
    return record


def build_schema(client: MilvusClient):
    schema = client.create_schema(auto_id=False, enable_dynamic_field=True)
    schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=ID_MAX)
    schema.add_field("content", DataType.VARCHAR, max_length=CONTENT_MAX)
    schema.add_field("source_name", DataType.VARCHAR, max_length=SOURCE_MAX)
    schema.add_field("page", DataType.INT64)
    schema.add_field("chunk_id", DataType.INT64)
    schema.add_field(VECTOR_FIELD, DataType.FLOAT_VECTOR, dim=DIM)
    return schema


def count_all(client: MilvusClient) -> int:
    raw = client.query(COLLECTION, filter="", output_fields=["count(*)"], limit=1)
    for row in raw or []:
        if isinstance(row, dict) and "count(*)" in row:
            return int(row["count(*)"])
    return 0


def count_where(client: MilvusClient, expr: str) -> int:
    try:
        raw = client.query(COLLECTION, filter=expr, output_fields=["count(*)"], limit=1)
    except Exception:
        return -1
    for row in raw or []:
        if isinstance(row, dict) and "count(*)" in row:
            return int(row["count(*)"])
    return 0


def describe(client: MilvusClient) -> dict:
    info = client.describe_collection(COLLECTION)
    return {f["name"]: f for f in info.get("fields", [])}


def main() -> int:
    if not os.path.isfile(JSONL):
        raise SystemExit(f"找不到数据文件：{JSONL}")
    rows = load_rows(JSONL)
    records = [to_record(r, i) for i, r in enumerate(rows)]
    log(f"读取 {len(rows)} 条 chunk，映射完成（主键 md5 去重后 {len({r['id'] for r in records})} 条）")
    log(f"数据文件: {JSONL}")
    log(f"目标库  : {DB}")
    log(f"集合    : {COLLECTION}")

    if DRY_RUN:
        sample = {k: (v[:60] + "…" if isinstance(v, str) and len(v) > 60 else v) for k, v in records[0].items()}
        log("样例记录: " + json.dumps(sample, ensure_ascii=False))
        log("预检通过（未连库、未加载模型）。")
        return 0

    # ---- 加载与查询端一致的本地 bge-m3 ----
    from config.settings import get_settings
    from contexts.medical_qa.infrastructure.embedding import BgeM3Embeddings

    t0 = time.time()
    embeddings = BgeM3Embeddings(settings=get_settings())
    vectors = embeddings.embed_documents([r["content"] for r in records])
    if len(vectors) != len(records):
        raise SystemExit(f"向量条数不符：{len(vectors)} != {len(records)}")
    if any(len(v) != DIM for v in vectors):
        raise SystemExit(f"向量维度不是 {DIM}")
    log(f"向量化完成：{len(vectors)} 条，dim={DIM}，耗时 {time.time() - t0:.1f}s")

    # ---- 备份（.db 是目录，必须 copytree）----
    if RESET and os.path.exists(DB):
        bak = f"{DB}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        if os.path.isdir(DB):
            shutil.copytree(DB, bak)
        else:
            shutil.copy2(DB, bak)
        log(f"已备份旧库 → {bak}")
    elif os.path.exists(DB) and not RESET:
        log("警告：目标库已存在但没有 --reset；本次只会按主键 upsert，旧数据不会删除。")

    client = MilvusClient(uri=DB)

    # ---- 校验旧集合：维度、字段、是否与旧库一致 ----
    if client.has_collection(COLLECTION):
        fields = describe(client)
        log(f"旧集合字段: {list(fields)}")
        old_dim = None
        for name, f in fields.items():
            if int(f.get("type", 0)) == int(DataType.FLOAT_VECTOR):
                old_dim = f.get("params", {}).get("dim")
        if old_dim is not None and int(old_dim) != DIM:
            raise SystemExit(
                f"旧库向量维度 {old_dim} 与 DIM={DIM} 不一致，拒绝执行"
                f"（查询端模型必须与建库模型一致）。"
            )
        missing = {"id", "content", "source_name", "page", "chunk_id", VECTOR_FIELD} - set(fields)
        if missing:
            raise SystemExit(f"旧集合缺少兼容字段 {sorted(missing)}，请人工确认后再跑。")
        if RESET:
            client.drop_collection(COLLECTION)
            log(f"已删除旧集合 {COLLECTION}（旧 1230 条随 drop 清除）")
        else:
            log("集合已存在：仅 upsert，不清理旧数据。")

    if not client.has_collection(COLLECTION):
        # 与旧库保持一致：不显式建索引。pymilvus 3.x + Milvus Lite 下，带索引的集合
        # 在新进程里处于 released 状态，query/search 会要求先 load()；而下游
        # MilvusLiteStore 不会 load。617 条规模走暴力检索即可。
        client.create_collection(COLLECTION, schema=build_schema(client))
        log(f"已创建集合 {COLLECTION}（dim={DIM}, 无索引, dynamic=True）")

    # ---- 导入 ----
    batch = 64
    for i in range(0, len(records), batch):
        chunk = []
        for rec, vec in zip(records[i:i + batch], vectors[i:i + batch]):
            item = dict(rec)
            item[VECTOR_FIELD] = [float(x) for x in vec]
            chunk.append(item)
        client.upsert(COLLECTION, chunk)
        log(f"  upsert {min(i + batch, len(records))}/{len(records)}")
    try:
        client.flush(COLLECTION)
    except Exception:
        pass

    # ---- 验收 ----
    total = count_all(client)
    log(f"\n[验收] 库内总数: {total}（期望 {len(records)}）")
    for t in ("body", "table", "figure", "abstract"):
        log(f"  {t}: {count_where(client, f'chunk_type == {json.dumps(t)}')}")
    log(f"  source 数: {len({r['source_name'] for r in records})}")

    qv = embeddings.embed_query("非勺型高血压 尿酸")
    hits = client.search(
        COLLECTION,
        data=[qv],
        limit=3,
        output_fields=["content", "source_name", "page", "chunk_id", "chunk_type", "title"],
    )
    for h in (hits[0] if hits else []):
        e = h.get("entity") or {}
        log(f"  score={h.get('distance', 0):.3f} | 第{e.get('page')}页/块{e.get('chunk_id')} | "
            f"{str(e.get('source_name'))[:40]} | {e.get('chunk_type')}")

    ok = total == len(records) and all(
        isinstance(h.get("entity", {}).get("page"), int) for h in (hits[0] if hits else [])
    )
    if not ok:
        log("验收未通过，请用备份目录回滚。")
        return 1
    log("\n验收通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

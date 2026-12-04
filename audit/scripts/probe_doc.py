"""探查单篇文献的 chunk 质量（只读）。"""

from __future__ import annotations

import json

from common import snapshot_settings, utf8_stdout

utf8_stdout()
s = snapshot_settings()
from pymilvus import MilvusClient

c = MilvusClient(uri=str(s.milvus_db_path))
coll = s.milvus_collection
name = "尿酸与肾素-血管紧张素系统激活和中青年非勺型高血压关系_NormalPdf.pdf"
rows = c.query(
    collection_name=coll,
    filter=f"source_name == {json.dumps(name, ensure_ascii=False)}",
    output_fields=["id", "content", "page", "chunk_id"],
    limit=3,
)
for r in rows:
    print(r["page"], r["chunk_id"], "|", " ".join(str(r["content"]).split())[:180])

like = c.query(
    collection_name=coll,
    filter=f'source_name == {json.dumps(name, ensure_ascii=False)} and content like "%尿酸%"',
    output_fields=["count(*)"],
    limit=1,
)
print("含『尿酸』的 chunk 数:", like)
c.close()

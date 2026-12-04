"""多路召回审计公共工具（只读）。

约束：
- 绝不写库、绝不改生产代码；仅调用只读客户端与查询接口；
- Milvus Lite 单进程独占 DB 目录（运行中的 127.0.0.1:8000 服务持有锁），
  因此对原始库只做**指纹记录**，所有读操作在**目录快照**上进行，
  不触碰原库任何字节。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
AUDIT_ROOT = PROJECT_ROOT / "audit"
OUT_DIR = AUDIT_ROOT / "out"
SNAPSHOT_DIR = AUDIT_ROOT / "milvus_snapshot.db"
MANIFEST_PATH = PROJECT_ROOT / "config" / "manifest.json"


def utf8_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)


def write_text(name: str, text: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / name
    path.write_text(text, encoding="utf-8")
    return path


def write_json(name: str, obj) -> Path:
    return write_text(name, dumps(obj) + "\n")


def read_json(name: str):
    return json.loads((OUT_DIR / name).read_text(encoding="utf-8"))


def _file_digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def dir_fingerprint(path: Path) -> dict:
    """目录级指纹：文件清单 + 大小 + 每个文件 sha256，再汇总成一个总 hash。"""
    files = []
    if path.exists():
        for item in sorted(path.rglob("*")):
            if item.is_file():
                stat = item.stat()
                try:
                    digest = _file_digest(item)
                except PermissionError:
                    # 运行中服务独占的文件（如 LOCK）：退化为 size+mtime 指纹
                    digest = f"LOCKED:{stat.st_size}:{stat.st_mtime_ns}"
                files.append(
                    {
                        "rel": str(item.relative_to(path)).replace("\\", "/"),
                        "size": stat.st_size,
                        "sha256": digest,
                    }
                )
    agg = hashlib.sha256(
        json.dumps([(f["rel"], f["size"], f["sha256"]) for f in files]).encode()
    ).hexdigest()
    return {"root": str(path), "file_count": len(files), "total_bytes": sum(f["size"] for f in files), "digest": agg, "files": files}


def ensure_snapshot(force: bool = False) -> Path:
    """把原始 Milvus 目录复制成快照；已存在且非 force 时复用。"""
    src = PROJECT_ROOT / "milvus_medical.db"
    if not src.exists():
        raise SystemExit(f"Milvus 目录不存在: {src}")
    if force and SNAPSHOT_DIR.exists():
        shutil.rmtree(SNAPSHOT_DIR)
    if not SNAPSHOT_DIR.exists():
        shutil.copytree(src, SNAPSHOT_DIR)
        lock = SNAPSHOT_DIR / "LOCK"
        if lock.exists():
            lock.unlink()
    return SNAPSHOT_DIR


def snapshot_settings():
    """返回把 milvus_db_path 指向快照的 Settings（其余与生产一致）。"""
    from config.settings import get_settings

    base = get_settings()
    return base.model_copy(update={"milvus_db_path": SNAPSHOT_DIR})


def read_manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def neo4j_client():
    from config.settings import get_settings
    from contexts.medical_qa.infrastructure.neo4j_client import Neo4jReadOnlyClient

    return Neo4jReadOnlyClient(settings=get_settings())


def graph_zero_state(client) -> dict:
    """图谱零写入校验口径：节点数 / 关系数 / 标签数 / 各标签节点数。"""
    node_count = int(client.query("MATCH (n) RETURN count(n) AS c")[0]["c"])
    rel_count = int(client.query("MATCH ()-[r]->() RETURN count(r) AS c")[0]["c"])
    label_rows = client.query("CALL db.labels() YIELD label RETURN label ORDER BY label")
    return {
        "node_count": node_count,
        "relationship_count": rel_count,
        "label_count": len(label_rows),
        "labels": [r["label"] for r in label_rows],
    }

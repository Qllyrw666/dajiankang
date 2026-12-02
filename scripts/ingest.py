"""S3 文献入库命令行入口（PDF → 切分 → 向量化 → Milvus Lite）。

本模块只保留**编排**职责（选文件 / 去重 / 组装服务 / 调 CLI）：
manifest 的读写与版本计算已下沉到
``contexts.medical_qa.infrastructure.kb_manifest``（修复 7），
此处的同名符号均为 **re-export**，既有 ``from scripts import ingest`` 用法不破。

知识库版本标识写入 ``config/manifest.json``：
- ``batch_id``：入库批次号（时间戳）；
- ``content_sha256``：只哈希「文件名:内容 SHA256」文档清单（语义不变）；
- ``kb_version``：文档清单 + 切分/模型/集合参数共同决定的 SHA256 前 16 位；
- ``kb_version_inputs``：参与哈希的 5 个参数。

用法：
    py -3.12 scripts/ingest.py                 # 默认 5 篇样本（S3 验收子集）
    py -3.12 scripts/ingest.py --all          # 全量 26 篇（按内容去重后 25 篇）
    py -3.12 scripts/ingest.py --limit 3
    py -3.12 scripts/ingest.py --db <临时db> --manifest <临时json>   # 测试用
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.logging_config import get_logger  # noqa: E402
from config.settings import Settings, get_settings  # noqa: E402
from contexts.medical_qa.infrastructure.document_store import DocumentStore  # noqa: E402
from contexts.medical_qa.infrastructure.embedding import BgeM3Embeddings  # noqa: E402
from contexts.medical_qa.infrastructure.kb_manifest import (  # noqa: E402
    MANIFEST_VERSION,
    aggregate_store_state,
    build_manifest,
    compute_content_hash,
    compute_kb_version,
    kb_version_inputs,
    load_manifest,
    write_manifest,
)
from contexts.medical_qa.infrastructure.milvus_client import MilvusLiteStore  # noqa: E402
from contexts.medical_qa.infrastructure.pdf_loader import PdfDocument, PdfDocumentLoader  # noqa: E402

logger = get_logger(__name__)

# S3 验收子集：覆盖高血压 / 糖尿病 / 临床指南，文本层良好、体量适中
SAMPLE_FILES: tuple[str, ...] = (
    "降钙素基因相关肽在原发性高血压病情监测中的作用_NormalPdf.pdf",
    "糖尿病住院病人的能量需要_NormalPdf.pdf",
    "冠心病合并2型糖尿病患者的临床及冠状动脉造影特点_NormalPdf.pdf",
    "中国H型高血压患者自述睡眠质量及其影响因素分析_NormalPdf.pdf",
    "BMJ基于心肾事件预防与体质量管理的2型糖尿病治疗药物动态临床实践指南解读.pdf",
)


class IngestConsistencyError(RuntimeError):
    """入库后一致性校验未通过；不写 manifest，由命令行入口以非 0 退出码结束。"""


def sha256_file(path: Path) -> str:
    """文件内容的 SHA256（用于内容去重与清单哈希）。"""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def select_files(data_dir: Path, *, all_files: bool = False, limit: int | None = None) -> list[Path]:
    """选择待入库 PDF；默认取 S3 样本清单。"""
    if all_files:
        paths = sorted(data_dir.glob("*.pdf"))
    else:
        paths = [data_dir / name for name in SAMPLE_FILES]
        missing = [str(p) for p in paths if not p.is_file()]
        if missing:
            raise FileNotFoundError("样本文献缺失: " + ", ".join(missing))
    if limit is not None:
        paths = paths[: max(0, int(limit))]
    return paths


def dedupe_by_content(paths: Sequence[Path]) -> tuple[list[Path], list[str], dict[str, str]]:
    """按文件内容 SHA256 去重；data/ 中存在一对内容完全相同的重复 PDF。"""
    kept: list[Path] = []
    hashes: dict[str, str] = {}
    duplicates: list[str] = []
    seen: set[str] = set()
    for path in paths:
        digest = sha256_file(path)
        if digest in seen:
            duplicates.append(path.name)
            continue
        seen.add(digest)
        kept.append(path)
        hashes[path.name] = digest
    return kept, duplicates, hashes


def run(
    *,
    data_dir: Path | None = None,
    db_path: Path | None = None,
    manifest_path: Path | None = None,
    all_files: bool = False,
    limit: int | None = None,
    settings: Settings | None = None,
    store: MilvusLiteStore | None = None,
    embeddings: BgeM3Embeddings | None = None,
) -> dict[str, Any]:
    """执行一次入库；返回 manifest（供脚本与测试复用）。

    ``store`` / ``embeddings`` 可注入以便测试复用同一连接与模型实例；
    注入的 store 由调用方负责关闭。
    """
    cfg = settings or get_settings()
    data = data_dir or cfg.data_dir
    target_manifest = manifest_path or (ROOT / "config" / "manifest.json")

    files = select_files(data, all_files=all_files, limit=limit)
    if not files:
        raise FileNotFoundError("未找到待入库的 PDF 文献。")
    kept, duplicates, hashes = dedupe_by_content(files)

    loader = PdfDocumentLoader(settings=cfg)
    documents = loader.load_paths(kept)

    owns_store = store is None
    store = store or MilvusLiteStore(
        db_path=db_path or cfg.milvus_db_path,
        collection=cfg.milvus_collection,
        settings=cfg,
    )
    service = DocumentStore(
        store=store,
        embeddings=embeddings or BgeM3Embeddings(settings=cfg),
        settings=cfg,
        kb_version=compute_kb_version(hashes, kb_version_inputs(cfg)),
    )
    try:
        result = service.ingest(documents)
        # 修复 5（复核补强）：入库结束后、连接关闭前从库反查当前状态（含历史
        # 批次遗留来源），manifest 描述「库当前状态」而非本次入参。
        # - 反查上限随库内真实行数放宽，避免 fetch_all 默认 1 万条静默截断；
        # - 聚合结果必须与库内总行数一致，否则说明反查不完整（截断 / 丢行 /
        #   空 source_name 脏数据），绝不写出一个不完整的 manifest；
        # - 读取失败统一包装为 IngestConsistencyError，不写 manifest、不泄露内部异常。
        # mismatch 时不反查、不写 manifest（修复 6）。
        store_state: dict[str, int] = {}
        if not result.mismatch:
            try:
                total_rows = int(store.count())
                store_rows = store.fetch_all(
                    ["source_name", "chunk_id"],
                    limit=max(10_000, total_rows + 1),
                )
                store_state = aggregate_store_state(store_rows)
            except Exception as exc:
                logger.error("入库后库状态读取失败: %s", type(exc).__name__)
                raise IngestConsistencyError(
                    "入库后库状态读取失败，manifest 未更新；请检查文献库后重试。"
                ) from None
            aggregated = sum(store_state.values())
            if aggregated != total_rows:
                logger.error(
                    "入库后库状态不完整: 库内行数=%s 反查聚合=%s", total_rows, aggregated
                )
                raise IngestConsistencyError(
                    "入库后库状态读取不完整，manifest 未更新；请检查文献库后重试。"
                )
    finally:
        if owns_store:
            service.close()

    # 修复 6：库内实际行数与期望不一致时绝不写 manifest，
    # 否则会产出一个与实际库内容不符的 kb_version（正是修复 1 要防的问题）。
    if result.mismatch:
        raise IngestConsistencyError(
            "入库一致性校验未通过，manifest 未更新；请检查文献库后重试。"
        )

    now = datetime.now()
    manifest = build_manifest(
        files=kept,
        hashes=hashes,
        documents=documents,
        chunk_count=result.chunks,
        batch_id=now.strftime("%Y%m%d-%H%M%S"),
        created_at=now.isoformat(timespec="seconds"),
        settings=cfg,
        duplicates_skipped=duplicates,
        store_state=store_state,
    )
    write_manifest(manifest, target_manifest)
    return manifest


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="S3 文献入库与知识库版本标识生成")
    parser.add_argument("--all", action="store_true", help="入库 data/ 下全部 PDF（按内容去重）")
    parser.add_argument("--limit", type=int, default=None, help="限制入库篇数")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--db", type=Path, default=None, help="Milvus Lite db 路径（测试用）")
    parser.add_argument("--manifest", type=Path, default=None, help="manifest 输出路径（测试用）")
    args = parser.parse_args(argv)

    try:
        manifest = run(
            data_dir=args.data_dir,
            db_path=args.db,
            manifest_path=args.manifest,
            all_files=args.all,
            limit=args.limit,
        )
    except IngestConsistencyError as exc:
        # 修复 6：简短结论 + 非 0 退出码，不打印堆栈、不泄露内部信息
        print(f"入库失败: {exc}")
        return 2
    except Exception as exc:  # 命令行入口只给简短结论，不泄露堆栈
        print(f"入库失败: {type(exc).__name__}: {exc}")
        return 1
    print(
        "入库完成: batch={batch_id} kb_version={kb_version} "
        "documents={document_count} chunks={chunk_count} "
        "skipped_duplicates={dup} manifest={path}".format(
            dup=len(manifest["duplicates_skipped"]),
            path=args.manifest or (ROOT / "config" / "manifest.json"),
            **{k: manifest[k] for k in ("batch_id", "kb_version", "document_count", "chunk_count")},
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


# 修复 7：同名 re-export —— 既有 `ing.compute_content_hash` / `ing.build_manifest`
# / `ing.load_manifest` / `ing.write_manifest` 等 import 与测试全部保持可用。
__all__ = [
    "SAMPLE_FILES",
    "IngestConsistencyError",
    "MANIFEST_VERSION",
    "sha256_file",
    "select_files",
    "dedupe_by_content",
    "compute_content_hash",
    "kb_version_inputs",
    "compute_kb_version",
    "build_manifest",
    "aggregate_store_state",
    "write_manifest",
    "load_manifest",
    "run",
    "main",
]

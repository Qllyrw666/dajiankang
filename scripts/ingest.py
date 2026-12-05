"""S3 文献入库命令行入口（PDF → 切分 → 向量化 → Milvus Lite）。

本模块只保留**编排**职责（选文件 / 去重 / 组装适配器 / 调用例 / 调 CLI）：
入库编排已下沉到 ``contexts.medical_qa.application.ingest_usecase``（方案 A），
``run()`` 是它的薄封装——**签名、返回值、异常语义与改造前完全一致**；
manifest 的读写与版本计算在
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
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.logging_config import get_logger  # noqa: E402
from config.settings import Settings, get_settings  # noqa: E402
from contexts.medical_qa.application.ingest_usecase import (  # noqa: E402
    IngestConsistencyError,
    IngestMode,
    IngestPlan,
    run_ingest,
    sha256_file,
)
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


class _DocumentStoreIngestAdapter:
    """把在线 ``DocumentStore`` + ``MilvusLiteStore`` 适配为 application 层的 IngestPort。

    适配器只做转发：ingest 模式**不传** ``dry_run``（兼容既有替身），
    库状态反查与释放分别转发到 store / service。
    """

    def __init__(self, service: Any, store: Any) -> None:
        self._service = service
        self._store = store

    def ingest(self, documents: Sequence[PdfDocument], *, dry_run: bool = False) -> Any:
        if dry_run:
            return self._service.ingest(documents, dry_run=True)
        return self._service.ingest(documents)

    def count(self) -> int:
        return int(self._store.count())

    def fetch_all(
        self, output_fields: Sequence[str] | None = None, *, limit: int = 10_000
    ) -> list[dict]:
        return self._store.fetch_all(output_fields, limit=limit)

    def close(self) -> None:
        self._service.close()


class _KbManifestAdapter:
    """manifest 组装 / 原子写 / 库状态聚合的端口适配（保持模块级可 monkeypatch）。"""

    def build(self, **kwargs: Any) -> dict[str, Any]:
        return build_manifest(**kwargs)

    def write(self, manifest: dict[str, Any], path: Path) -> None:
        write_manifest(manifest, path)

    def aggregate_store_state(self, rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
        return aggregate_store_state(rows)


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
    注入的 store 由调用方负责关闭。编排细节见
    ``contexts.medical_qa.application.ingest_usecase.run_ingest``。
    """
    cfg = settings or get_settings()
    data = data_dir or cfg.data_dir
    target_manifest = manifest_path or (ROOT / "config" / "manifest.json")

    files = select_files(data, all_files=all_files, limit=limit)
    if not files:
        raise FileNotFoundError("未找到待入库的 PDF 文献。")
    kept, duplicates, hashes = dedupe_by_content(files)

    loader = PdfDocumentLoader(settings=cfg)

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

    outcome = run_ingest(
        plan=IngestPlan(files=tuple(kept), duplicates=tuple(duplicates), hashes=dict(hashes)),
        loader=loader,
        mode=IngestMode.INGEST,
        ingest_port=_DocumentStoreIngestAdapter(service, store),
        manifest_port=_KbManifestAdapter(),
        manifest_path=target_manifest,
        settings=cfg,
        close_port=owns_store,
    )
    return dict(outcome.manifest or {})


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

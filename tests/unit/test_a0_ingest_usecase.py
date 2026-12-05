"""A0 入库 usecase 与入库互斥锁单测。

锁定：
- 三模式语义（parse_only 不碰向量库 / dry_run 只向量化不删不插 / ingest 全流程）；
- 一致性守护（mismatch / 反查失败 / 反查不完整 → 同一 IngestConsistencyError，不写 manifest）；
- ``scripts.ingest`` 薄封装边界：签名不变、异常同一类对象、``sha256_file`` 同对象重导出；
- 入库锁：非阻塞、占用即 ``IngestBusyError("已有入库/重建任务在运行")``、释放后可再取。

不加载 BGE-M3、不连 Milvus / Neo4j、不动正式库与 manifest。
"""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest

from contexts.medical_qa.application import ingest_usecase as uc
from scripts import ingest as ing

pytestmark = pytest.mark.unit


# ---------------- 替身 ----------------


class _Doc:
    def __init__(self, name: str, chunks: int) -> None:
        self.source_name = name
        self.chunks = tuple(range(chunks))
        self.has_text = chunks > 0

    @property
    def chunk_count(self) -> int:
        return len(self.chunks)


class _Loader:
    def __init__(self, docs: list[_Doc]) -> None:
        self._docs = docs
        self.calls: list[list[Path]] = []

    def load_paths(self, paths: Any) -> list[_Doc]:
        self.calls.append(list(paths))
        return list(self._docs)


class _Result:
    def __init__(self, chunks: int, mismatch: bool = False) -> None:
        self.chunks = chunks
        self.mismatch = mismatch


class _Port:
    def __init__(self, *, result: _Result, rows: list[dict] | None = None,
                 total: int | None = None, fail_count: bool = False) -> None:
        self._result = result
        self._rows = rows if rows is not None else []
        self._total = total if total is not None else len(self._rows)
        self._fail_count = fail_count
        self.ingest_calls: list[tuple[int, bool]] = []
        self.count_calls = 0
        self.fetch_limits: list[int] = []
        self.closed = 0

    def ingest(self, documents: Any, *, dry_run: bool = False) -> _Result:
        self.ingest_calls.append((len(list(documents)), dry_run))
        return self._result

    def count(self) -> int:
        self.count_calls += 1
        if self._fail_count:
            raise RuntimeError("internal milvus detail")
        return self._total

    def fetch_all(self, output_fields: Any = None, *, limit: int = 10_000) -> list[dict]:
        self.fetch_limits.append(int(limit))
        return list(self._rows)

    def close(self) -> None:
        self.closed += 1


class _Manifest:
    def __init__(self) -> None:
        self.built: list[dict[str, Any]] = []
        self.written: list[tuple[dict[str, Any], Path]] = []
        self.rows_seen: list[Any] = []

    def build(self, **kwargs: Any) -> dict[str, Any]:
        self.built.append(kwargs)
        return {"kb_version": "v-test", "batch_id": kwargs["batch_id"]}

    def write(self, manifest: dict[str, Any], path: Path) -> None:
        self.written.append((manifest, Path(path)))

    def aggregate_store_state(self, rows: Any) -> dict[str, int]:
        self.rows_seen.append(list(rows))
        state: dict[str, int] = {}
        for row in rows:
            name = str(row.get("source_name") or "")
            if name:
                state[name] = state.get(name, 0) + 1
        return state


def _plan(tmp_path: Path) -> uc.IngestPlan:
    a = tmp_path / "a.pdf"
    b = tmp_path / "b.pdf"
    a.write_bytes(b"a")
    b.write_bytes(b"b")
    return uc.IngestPlan(files=(a, b), duplicates=("dup.pdf",), hashes={"a.pdf": "a" * 64, "b.pdf": "b" * 64})


# ---------------- 三模式 ----------------


def test_parse_only_needs_no_port_and_touches_nothing(tmp_path: Path):
    loader = _Loader([_Doc("a.pdf", 3), _Doc("b.pdf", 0)])
    outcome = uc.run_ingest(plan=_plan(tmp_path), loader=loader, mode=uc.IngestMode.PARSE_ONLY)

    assert outcome.mode is uc.IngestMode.PARSE_ONLY
    assert outcome.document_count == 2
    assert outcome.parsed_chunks == 3
    assert outcome.empty_text_sources == ("b.pdf",)
    assert outcome.written_chunks == 0
    assert outcome.manifest is None
    assert loader.calls and len(loader.calls[0]) == 2


def test_parse_only_rejects_missing_port_only_for_write_modes(tmp_path: Path):
    loader = _Loader([_Doc("a.pdf", 1)])
    with pytest.raises(ValueError):
        uc.run_ingest(plan=_plan(tmp_path), loader=loader, mode=uc.IngestMode.DRY_RUN)
    with pytest.raises(ValueError):
        uc.run_ingest(plan=_plan(tmp_path), loader=loader, mode=uc.IngestMode.INGEST)


def test_dry_run_vectorizes_but_never_reads_store_state_or_writes_manifest(tmp_path: Path):
    port = _Port(result=_Result(0))
    manifest = _Manifest()
    outcome = uc.run_ingest(
        plan=_plan(tmp_path), loader=_Loader([_Doc("a.pdf", 2)]),
        mode=uc.IngestMode.DRY_RUN, ingest_port=port, manifest_port=manifest,
        manifest_path=tmp_path / "m.json", settings=object(),
    )
    assert port.ingest_calls == [(1, True)]
    assert port.count_calls == 0 and port.fetch_limits == []
    assert manifest.written == [] and outcome.manifest is None


def test_ingest_full_flow_reads_store_state_and_writes_manifest(tmp_path: Path):
    rows = [{"source_name": "a.pdf", "chunk_id": 0}, {"source_name": "a.pdf", "chunk_id": 1}]
    port = _Port(result=_Result(2), rows=rows)
    manifest = _Manifest()
    outcome = uc.run_ingest(
        plan=_plan(tmp_path), loader=_Loader([_Doc("a.pdf", 2)]),
        mode=uc.IngestMode.INGEST, ingest_port=port, manifest_port=manifest,
        manifest_path=tmp_path / "m.json", settings=object(), close_port=True,
    )
    assert port.ingest_calls == [(1, False)]  # ingest 模式不传 dry_run
    assert port.count_calls == 1
    assert port.fetch_limits == [10_000]
    assert port.closed == 1
    assert outcome.manifest == {"kb_version": "v-test", "batch_id": manifest.built[0]["batch_id"]}
    assert manifest.written and manifest.written[0][1] == tmp_path / "m.json"
    assert manifest.built[0]["store_state"] == {"a.pdf": 2}
    assert manifest.built[0]["duplicates_skipped"] == ["dup.pdf"]


def test_ingest_fetch_limit_tracks_store_count(tmp_path: Path):
    port = _Port(result=_Result(1), rows=[], total=12_000)
    manifest = _Manifest()
    with pytest.raises(uc.IngestConsistencyError):
        uc.run_ingest(
            plan=_plan(tmp_path), loader=_Loader([_Doc("a.pdf", 1)]),
            mode=uc.IngestMode.INGEST, ingest_port=port, manifest_port=manifest,
            manifest_path=tmp_path / "m.json", settings=object(),
        )
    assert port.fetch_limits and port.fetch_limits[-1] >= 12_001
    assert manifest.written == []


def test_ingest_mismatch_raises_and_writes_nothing(tmp_path: Path):
    port = _Port(result=_Result(1, mismatch=True))
    manifest = _Manifest()
    with pytest.raises(uc.IngestConsistencyError) as exc:
        uc.run_ingest(
            plan=_plan(tmp_path), loader=_Loader([_Doc("a.pdf", 1)]),
            mode=uc.IngestMode.INGEST, ingest_port=port, manifest_port=manifest,
            manifest_path=tmp_path / "m.json", settings=object(),
        )
    assert "一致性校验未通过" in str(exc.value)
    assert port.count_calls == 0 and manifest.written == []


def test_ingest_wraps_store_read_failure_without_leaking_detail(tmp_path: Path):
    port = _Port(result=_Result(1), fail_count=True)
    manifest = _Manifest()
    with pytest.raises(uc.IngestConsistencyError) as exc:
        uc.run_ingest(
            plan=_plan(tmp_path), loader=_Loader([_Doc("a.pdf", 1)]),
            mode=uc.IngestMode.INGEST, ingest_port=port, manifest_port=manifest,
            manifest_path=tmp_path / "m.json", settings=object(),
        )
    assert "读取失败" in str(exc.value)
    assert "internal milvus detail" not in str(exc.value)
    assert manifest.written == []


def test_ingest_rejects_incomplete_store_state(tmp_path: Path):
    port = _Port(result=_Result(1), rows=[{"source_name": "a.pdf", "chunk_id": 0}], total=2)
    manifest = _Manifest()
    with pytest.raises(uc.IngestConsistencyError) as exc:
        uc.run_ingest(
            plan=_plan(tmp_path), loader=_Loader([_Doc("a.pdf", 1)]),
            mode=uc.IngestMode.INGEST, ingest_port=port, manifest_port=manifest,
            manifest_path=tmp_path / "m.json", settings=object(),
        )
    assert "不完整" in str(exc.value)
    assert manifest.written == []


# ---------------- 端口与分层 ----------------


def test_usecase_module_never_imports_infrastructure_or_scripts():
    source = Path(uc.__file__).read_text(encoding="utf-8")
    for forbidden in ("infrastructure", "scripts", "pymilvus", "fastapi"):
        assert f"import {forbidden}" not in source
        assert f"from {forbidden}" not in source


def test_plan_files_dedupes_by_content(tmp_path: Path):
    a = tmp_path / "a.pdf"
    b = tmp_path / "b.pdf"
    a.write_bytes(b"same")
    b.write_bytes(b"same")
    plan = uc.plan_files([a, b])
    assert [p.name for p in plan.files] == ["a.pdf"]
    assert plan.duplicates == ("b.pdf",)
    assert set(plan.hashes) == {"a.pdf"}


# ---------------- scripts.ingest 薄封装边界 ----------------


def test_run_signature_is_unchanged():
    params = inspect.signature(ing.run).parameters
    assert set(params) == {
        "data_dir", "db_path", "manifest_path", "all_files",
        "limit", "settings", "store", "embeddings",
    }
    for name in ("data_dir", "db_path", "manifest_path", "settings", "store", "embeddings"):
        assert params[name].default is None
    assert params["all_files"].default is False


def test_error_class_and_sha256_are_same_objects():
    assert ing.IngestConsistencyError is uc.IngestConsistencyError
    assert ing.sha256_file is uc.sha256_file


def test_reexported_manifest_helpers_are_unchanged():
    from contexts.medical_qa.infrastructure import kb_manifest as km

    for name in (
        "compute_content_hash", "kb_version_inputs", "compute_kb_version",
        "build_manifest", "write_manifest", "load_manifest",
    ):
        assert getattr(ing, name) is getattr(km, name)


# ---------------- 入库互斥锁 ----------------


def test_lock_is_non_blocking_and_releases(tmp_path: Path):
    from contexts.medical_qa.infrastructure.ingest_lock import (
        BUSY_MESSAGE,
        IngestBusyError,
        acquire_ingest_lock,
    )

    lock_path = tmp_path / "ingest.lock"
    with acquire_ingest_lock(lock_path):
        assert lock_path.is_file()
        with pytest.raises(IngestBusyError) as exc:
            with acquire_ingest_lock(lock_path):
                pytest.fail("被占用时不得再次获取成功")
        assert str(exc.value) == BUSY_MESSAGE == "已有入库/重建任务在运行"
    # 释放后可再次获取
    with acquire_ingest_lock(lock_path):
        pass


def test_lock_default_path_is_runtime_ingest_lock():
    from contexts.medical_qa.infrastructure.ingest_lock import DEFAULT_INGEST_LOCK_PATH

    assert DEFAULT_INGEST_LOCK_PATH.name == "ingest.lock"
    assert DEFAULT_INGEST_LOCK_PATH.parent.name == "runtime"

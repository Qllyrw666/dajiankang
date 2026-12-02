"""S2-2 集成测试：Milvus Lite 集合与基础操作。

使用 pytest 的 tmp_path 生成临时 .db 文件并在结束时清理，不污染项目根目录的
milvus_medical.db。稀疏向量能力探测结论写入 S2 报告，不改变 S3 方案。
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from config.settings import get_settings
from contexts.medical_qa.infrastructure import milvus_client as module
from contexts.medical_qa.infrastructure.errors import (
    ConfigurationError,
    ServiceUnavailableError,
)
from contexts.medical_qa.infrastructure.milvus_client import (
    MilvusLiteStore,
    probe_sparse_vector_support,
)

pytestmark = pytest.mark.integration

DIM = 1024


def _vector(index: int = 0) -> list[float]:
    vec = [0.0] * DIM
    vec[index] = 1.0
    return vec


def _records():
    return [
        {"id": "a", "content": "高血压患者宜吃芹菜", "source_name": "docA.pdf", "page": 1, "chunk_id": 0, "vector": _vector(0)},
        {"id": "b", "content": "糖尿病饮食注意事项", "source_name": "docA.pdf", "page": 2, "chunk_id": 1, "vector": _vector(1)},
        {"id": "c", "content": "感冒的常规检查项目", "source_name": "docB.pdf", "page": 3, "chunk_id": 2, "vector": _vector(2)},
    ]


@pytest.fixture
def store(tmp_path):
    instance = MilvusLiteStore(db_path=tmp_path / "s2_test.db", collection="s2_test")
    yield instance
    try:
        instance.drop_collection()
    except Exception:
        pass
    instance.close()
    for leftover in tmp_path.glob("s2_test.db*"):
        try:
            leftover.unlink()
        except Exception:
            pass


def test_create_collection_is_idempotent(store):
    assert store.ensure_collection() is True
    assert store.ensure_collection() is False
    assert store.ping() is True


def test_insert_search_and_delete(store):
    assert store.insert(_records()) == 3
    assert store.count() == 3
    hits = store.search(_vector(0), top_k=3)
    assert len(hits) == 3
    assert hits[0]["id"] == "a", "同向向量应排第一"
    assert hits[0]["score"] >= hits[1]["score"] >= hits[2]["score"]
    assert set(hits[0]) >= {"id", "content", "source_name", "page", "chunk_id", "score"}
    assert hits[0]["content"] == "高血压患者宜吃芹菜"

    assert store.delete(ids=["a"]) == 1
    assert store.count() == 2
    assert all(hit["id"] != "a" for hit in store.search(_vector(0), top_k=3))


def test_empty_collection_search_returns_empty(store):
    store.ensure_collection()
    assert store.count() == 0
    assert store.search(_vector(0), top_k=5) == []


def test_search_without_collection_returns_empty(store):
    """集合尚未创建时检索应返回空列表，不报错（12.6）。"""
    assert store.search(_vector(0), top_k=5) == []


def test_search_with_filter_expression(store):
    store.insert(_records())
    hits = store.search([1.0 / (DIM ** 0.5)] * DIM, top_k=5, filter_expr='source_name == "docB.pdf"')
    assert hits and all(hit["source_name"] == "docB.pdf" for hit in hits)


@pytest.mark.parametrize(
    "record",
    [
        {"id": "x", "content": "t", "vector": [0.0] * 8},
        {"content": "t", "vector": _vector(0)},
    ],
)
def test_invalid_record_is_rejected(store, record):
    with pytest.raises(ConfigurationError):
        store.insert([record])


def test_invalid_query_dimension_is_rejected(store):
    with pytest.raises(ConfigurationError):
        store.search([0.1, 0.2], top_k=2)


def test_ping_false_when_client_unavailable(tmp_path, monkeypatch):
    class BrokenClient:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("internal failure with /secret/path")

    monkeypatch.setattr(module, "MilvusClient", BrokenClient)
    instance = MilvusLiteStore(db_path=tmp_path / "bad.db", collection="bad")
    assert instance.ping() is False


def test_search_failure_is_wrapped_without_internal_details(store, monkeypatch):
    store.ensure_collection()
    fake = MagicMock()
    fake.has_collection.return_value = True
    fake.search.side_effect = RuntimeError("internal db path /secret/db.file")
    monkeypatch.setattr(store, "_get_client", lambda: fake)
    with pytest.raises(ServiceUnavailableError) as excinfo:
        store.search(_vector(0), top_k=2)
    message = str(excinfo.value)
    assert "/secret/" not in message
    assert "Traceback" not in message


def test_sparse_vector_capability_probe():
    """实测结论写入 S2 报告；S3 方案不因本结论改变。"""
    result = probe_sparse_vector_support()
    assert isinstance(result["supported"], bool)
    assert result["schema"] is True, f"稀疏向量 schema 探测失败: {result['detail']}"
    assert result["insert"] is True
    assert result["index"] is True
    assert result["search"] is True
    assert result["supported"] is True


def test_temp_db_does_not_pollute_project_db(store):
    assert store.db_path != Path(get_settings().milvus_db_path)

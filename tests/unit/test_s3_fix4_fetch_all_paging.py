"""修复 4（P1）单测：fetch_all 主键游标分页 + 截断告警。

验收：
- mock ``client.query`` 分两页返回 → 结果完整、无重复、恰好调用两次，
  且第 2 次 filter 带 ``id > last_id`` 游标；
- 页内重复 id 被 ``seen`` 去重；
- 累计达到 ``limit`` 上限时触发「索引可能不完整」告警；
- 既有签名 ``fetch_all(output_fields)`` 向后兼容、空集合返回 []；
- 真实临时库「单页取全」路径完整无遗漏（本项目 197 chunk < page_size 2000）。

不加载模型、不连 Neo4j、不动正式库与 .env。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from contexts.medical_qa.infrastructure.milvus_client import MilvusLiteStore

pytestmark = pytest.mark.unit


class PagingClient:
    """按预设页序列应答 query 的假客户端；记录每次 filter / limit。"""

    def __init__(self, pages: list[list[dict]]) -> None:
        self.pages = list(pages)
        self.calls: list[dict[str, Any]] = []

    def has_collection(self, _name: str) -> bool:
        return True

    def query(self, *, collection_name: str, filter: str, output_fields: list[str], limit: int, **_kw: Any):
        self.calls.append({"filter": filter, "limit": limit, "output_fields": output_fields})
        return self.pages.pop(0) if self.pages else []

    def close(self) -> None:
        return None


def _store_with_fake(tmp_path: Path, client: PagingClient) -> MilvusLiteStore:
    store = MilvusLiteStore(db_path=tmp_path / "paging.db", collection="c")
    # 绕过真实连接，仅验证分页算法（替身与具体客户端类型不同，定向忽略）
    store._client = client  # type: ignore[assignment]
    return store


def test_two_pages_complete_dedup_exactly_two_calls(tmp_path: Path):
    """要求 4：分两页 → 完整、无重复、恰好调用两次。"""
    client = PagingClient([
        [{"id": "a", "content": "A"}, {"id": "b", "content": "B"}],  # 满页
        [{"id": "c", "content": "C"}],                                  # 不足一页
    ])
    store = _store_with_fake(tmp_path, client)
    rows = store.fetch_all(["id", "content"], limit=10, page_size=2)

    assert [r["id"] for r in rows] == ["a", "b", "c"], "三页数据必须全部取回"
    assert len({r["id"] for r in rows}) == len(rows), "不得出现重复 id"
    assert len(client.calls) == 2, "满页 1 次 + 不足一页 1 次 = 恰好两次"
    assert client.calls[0]["filter"] == "", "首页 filter 为空"
    # 因 Milvus Lite query 无序，每页取回全部候选（上限 limit），应用层按
    # page_size 切片消费；page_size 体现在「每页消费条数」而非 query 的 limit。
    assert client.calls[0]["limit"] == 10
    assert client.calls[1]["filter"].startswith("id > "), "第 2 页必须使用 id 游标"
    assert json.dumps("b", ensure_ascii=False) in client.calls[1]["filter"], "游标应为首页消费的最大 id"


def test_duplicate_ids_across_pages_are_deduplicated(tmp_path: Path):
    """页间返回重复 id 时 seen 去重，结果不重复。"""
    client = PagingClient([
        [{"id": "a"}, {"id": "b"}],   # 满页
        [{"id": "b"}, {"id": "c"}],   # 满页且 b 重复
        [],                            # 空页 → 结束
    ])
    store = _store_with_fake(tmp_path, client)
    rows = store.fetch_all(["id"], limit=10, page_size=2)
    ids = [r["id"] for r in rows]
    assert sorted(ids) == ["a", "b", "c"]
    assert len(ids) == len(set(ids)) == 3


def test_warns_when_limit_reached(tmp_path: Path, caplog):
    """要求 1：len(rows) >= limit 时告警「索引可能不完整」。"""
    client = PagingClient([
        [{"id": "a", "content": "A"}, {"id": "b", "content": "B"}],  # 恰好满 limit
    ])
    store = _store_with_fake(tmp_path, client)
    with caplog.at_level(logging.WARNING):
        rows = store.fetch_all(["id", "content"], limit=2, page_size=2)
    assert len(rows) == 2
    assert "BM25 语料达到上限 2" in caplog.text
    assert "索引可能不完整" in caplog.text
    assert len(client.calls) == 1, "达到上限即停止，不再发起下一页查询"


def test_no_warning_below_limit(tmp_path: Path, caplog):
    client = PagingClient([[{"id": "a"}, {"id": "b"}], [{"id": "c"}]])
    store = _store_with_fake(tmp_path, client)
    with caplog.at_level(logging.WARNING):
        rows = store.fetch_all(["id"], limit=10, page_size=2)
    assert len(rows) == 3
    assert "索引可能不完整" not in caplog.text


def test_signature_backward_compatible_and_empty_collection(tmp_path: Path):
    """既有 fetch_all(output_fields) 调用不传新参数仍可用；空集合返回 []。"""
    store = MilvusLiteStore(db_path=tmp_path / "real.db", collection="c")
    try:
        assert store.fetch_all(["id", "content"]) == []
        vec = [1.0] + [0.0] * 1023
        store.insert([
            {"id": "id_003", "content": "c3", "source_name": "a.pdf", "page": 1, "chunk_id": 0, "vector": vec},
            {"id": "id_001", "content": "c1", "source_name": "a.pdf", "page": 1, "chunk_id": 1, "vector": vec},
            {"id": "id_002", "content": "c2", "source_name": "b.pdf", "page": 2, "chunk_id": 0, "vector": vec},
        ])
        rows = store.fetch_all(["id", "content"])
        assert sorted(r["id"] for r in rows) == ["id_001", "id_002", "id_003"], "单页取全，无遗漏"
        assert len(rows) == len({r["id"] for r in rows})
    finally:
        store.close()


def test_real_db_paginates_with_small_page_size(tmp_path: Path):
    """真实临时库：page_size=2 时多页游标能取全（id 字典序单调，不依赖 query 顺序）。"""
    store = MilvusLiteStore(db_path=tmp_path / "real2.db", collection="c")
    try:
        vec = [1.0] + [0.0] * 1023
        ids = [f"id_{i:03d}" for i in range(1, 6)]
        store.insert([
            {"id": i, "content": i, "source_name": "a.pdf", "page": 1, "chunk_id": 0, "vector": vec}
            for i in reversed(ids)  # 故意逆序插入
        ])
        rows = store.fetch_all(["id", "content"], limit=100, page_size=2)
        assert sorted(r["id"] for r in rows) == ids, "5 条全部取回"
        assert len(rows) == len({r["id"] for r in rows}) == 5
    finally:
        store.close()

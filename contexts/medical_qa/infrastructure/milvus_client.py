"""Milvus Lite 向量存储适配器（S2-2）。

- 本地 ``.db`` 文件由 ``pymilvus.MilvusClient`` 管理，无需外部服务；
- 集合字段固定：id / content / source_name / page / chunk_id / vector(FLOAT_VECTOR, 1024)；
- ``enable_dynamic_field=True``：S3 可追加文献元数据而不改 schema；
- 所有异常统一包装为 InfrastructureError 子类，不泄露内部信息（12.1 / 12.6）。

S2 只做集合与基础操作能力验证；PDF 解析、切分、混合检索属于 S3。
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from pymilvus import DataType, MilvusClient

from config.logging_config import get_logger
from config.settings import Settings, get_settings

from .errors import ConfigurationError, ServiceUnavailableError

logger = get_logger(__name__)

DEFAULT_DIMENSION = 1024
_VECTOR_FIELD = "vector"
_OUTPUT_FIELDS = ["content", "source_name", "page", "chunk_id"]


class MilvusLiteStore:
    """Milvus Lite 集合封装；构造不创建文件，首次使用时懒连接。"""

    def __init__(
        self,
        db_path: Path | str | None = None,
        collection: str | None = None,
        dimension: int = DEFAULT_DIMENSION,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._db_path = Path(db_path) if db_path is not None else Path(self._settings.milvus_db_path)
        self._collection = collection or self._settings.milvus_collection
        self._dimension = int(dimension)
        self._client: MilvusClient | None = None

    @property
    def collection_name(self) -> str:
        return self._collection

    @property
    def db_path(self) -> Path:
        return self._db_path

    @property
    def dimension(self) -> int:
        return self._dimension

    def _get_client(self) -> MilvusClient:
        if self._client is None:
            try:
                self._db_path.parent.mkdir(parents=True, exist_ok=True)
                # pymilvus 默认 keepalive=10s 且允许空闲探测，会触发 Milvus Lite 的
                # too_many_pings（ENHANCE_YOUR_CALM）GOAWAY，导致通道反复重建。
                # 放宽到 2 分钟并关闭空闲探测，连接更稳定（不影响查询语义）。
                self._client = MilvusClient(
                    uri=str(self._db_path),
                    grpc_options={
                        "grpc.keepalive_time_ms": 120_000,
                        "grpc.keepalive_permit_without_calls": False,
                    },
                )
            except Exception as exc:
                logger.warning("Milvus Lite 客户端创建失败: %s", type(exc).__name__)
                raise ServiceUnavailableError() from None
        return self._client

    def ensure_collection(self) -> bool:
        """幂等建集合；返回 True 表示本次新建，False 表示已存在。"""
        client = self._get_client()
        try:
            if client.has_collection(self._collection):
                return False
            schema = client.create_schema(auto_id=False, enable_dynamic_field=True)
            schema.add_field(
                field_name="id", datatype=DataType.VARCHAR, max_length=64, is_primary=True
            )
            schema.add_field(
                field_name="content", datatype=DataType.VARCHAR, max_length=8192
            )
            schema.add_field(
                field_name="source_name", datatype=DataType.VARCHAR, max_length=512
            )
            schema.add_field(field_name="page", datatype=DataType.INT64)
            schema.add_field(field_name="chunk_id", datatype=DataType.INT64)
            schema.add_field(
                field_name=_VECTOR_FIELD,
                datatype=DataType.FLOAT_VECTOR,
                dim=self._dimension,
            )
            client.create_collection(collection_name=self._collection, schema=schema)
            return True
        except Exception as exc:
            logger.warning("Milvus 建集合失败: %s", type(exc).__name__)
            raise ServiceUnavailableError() from None

    def _normalize(self, record: Mapping[str, Any]) -> dict:
        vector = record.get(_VECTOR_FIELD)
        if vector is None or len(vector) != self._dimension:
            raise ConfigurationError("向量维度不匹配，系统已拒绝写入。")
        record_id = record.get("id")
        if not record_id:
            raise ConfigurationError("记录缺少 id，系统已拒绝写入。")
        return {
            "id": str(record_id),
            "content": str(record.get("content") or ""),
            "source_name": str(record.get("source_name") or ""),
            "page": int(record.get("page") or 0),
            "chunk_id": int(record.get("chunk_id") or 0),
            _VECTOR_FIELD: [float(x) for x in vector],
        }

    def insert(self, records: Iterable[Mapping[str, Any]]) -> int:
        """插入文档块；返回插入条数。"""
        payload = [self._normalize(r) for r in records]
        if not payload:
            return 0
        self.ensure_collection()
        try:
            result = self._get_client().insert(self._collection, payload)
        except ConfigurationError:
            raise
        except Exception as exc:
            logger.warning("Milvus 插入失败: %s", type(exc).__name__)
            raise ServiceUnavailableError() from None
        if isinstance(result, dict):
            return int(result.get("insert_count", len(payload)))
        return len(payload)

    def search(
        self,
        vector: list[float],
        top_k: int = 5,
        *,
        filter_expr: str = "",
        timeout: float | None = None,
    ) -> list[dict]:
        """稠密向量检索；空集合 / 集合不存在时返回空列表且不报错（12.6）。

        ``timeout`` 透传给 pymilvus（秒）：文献检索是可选增强能力，卡住时必须
        快速失败交给降级链，而不是把整条问答拖到接口超时（评审 §4.4）。
        """
        if len(vector) != self._dimension:
            raise ConfigurationError("查询向量维度不匹配。")
        client = self._get_client()
        try:
            if not client.has_collection(self._collection):
                return []
            kwargs: dict[str, Any] = {}
            if timeout is not None and float(timeout) > 0:
                kwargs["timeout"] = float(timeout)
            raw = client.search(
                collection_name=self._collection,
                data=[list(map(float, vector))],
                limit=max(1, int(top_k)),
                output_fields=list(_OUTPUT_FIELDS),
                filter=filter_expr or "",
                **kwargs,
            )
            hits = raw[0] if raw else []
            rows: list[dict] = []
            for hit in hits:
                entity = dict(hit.get("entity") or {})
                rows.append(
                    {
                        "id": hit.get("id"),
                        "score": float(hit.get("distance", 0.0)),
                        **entity,
                    }
                )
            return rows
        except ServiceUnavailableError:
            raise
        except Exception as exc:
            logger.warning("Milvus 检索失败: %s", type(exc).__name__)
            raise ServiceUnavailableError() from None

    def delete(
        self,
        ids: list[str] | None = None,
        *,
        filter_expr: str | None = None,
    ) -> int:
        """按 id 或过滤表达式删除；返回受影响条数（0 表示无匹配）。"""
        client = self._get_client()
        if not client.has_collection(self._collection):
            return 0
        try:
            result = client.delete(
                self._collection,
                ids=ids,
                filter=filter_expr,
            )
        except Exception as exc:
            logger.warning("Milvus 删除失败: %s", type(exc).__name__)
            raise ServiceUnavailableError() from None
        if isinstance(result, dict):
            return int(result.get("delete_count", 0))
        if isinstance(result, (list, tuple)):
            return len(result)
        return 0

    def fetch_all(
        self,
        output_fields: Sequence[str] | None = None,
        *,
        limit: int = 10_000,
        page_size: int = 2000,
    ) -> list[dict]:
        """分页取回集合内全部文本块（S3 应用层 BM25 索引的数据源，修复 4）。

        - 按主键 ``id`` 升序游标翻页：首页 ``filter=""``，其后每页
          ``filter='id > "last_id"'``；每页**逻辑消费** ``page_size`` 条，
          直到候选不足一页或累计达到总量上限 ``limit``；
        - ``limit`` 是 BM25 语料总量上限；**达到上限时告警**「索引可能不完整」，
          避免大知识库下静默截断而无人察觉；
        - 集合不存在返回空列表；query 返回 list / ``{"data": [...]}`` 均兼容；
        - 签名向后兼容：既有 ``fetch_all(output_fields)`` 调用不受影响。

        实现说明（**keyset pagination 在无序数据源上的正确形式**）：
        Milvus Lite 的 ``query`` 实测**不保证按主键有序**（返回插入顺序，
        ``order_by`` 亦无效），若直接 ``id > last_id`` + ``limit=page_size``
        并用「页内最大 id」作游标会漏数据。因此每页取回**全部**
        ``id > last_id`` 候选（单次上限 ``limit``），在应用层按 id 升序排序、
        用 ``seen`` 去重后消费前 ``page_size`` 条，游标推进到本页消费的最大 id。
        这样游标严格单调、不重不漏，且不依赖服务端返回顺序。单页即可取全时
        （本项目 197 ~ 全量数千 chunk « 默认 page_size 2000）等价于一次取回。
        """
        client = self._get_client()
        if not client.has_collection(self._collection):
            return []
        fields = list(output_fields or _OUTPUT_FIELDS)
        if "id" not in fields:
            fields.insert(0, "id")
        limit = max(1, int(limit))
        page_size = max(1, min(int(page_size), limit))

        collected: list[dict] = []
        seen: set[str] = set()
        last_id: str | None = None
        truncated = False
        while len(collected) < limit:
            batch = min(page_size, limit - len(collected))
            expr = "" if last_id is None else f"id > {json.dumps(last_id, ensure_ascii=False)}"
            try:
                raw = client.query(
                    collection_name=self._collection,
                    filter=expr,
                    output_fields=fields,
                    limit=limit,  # 取回全部剩余候选，避免服务端无序导致漏数据
                )
            except Exception as exc:
                logger.warning("Milvus 全量取回失败: %s", type(exc).__name__)
                raise ServiceUnavailableError() from None
            # pymilvus 3.x 返回 list 子类 HybridExtraList（元素为 dict）；
            # 兼容旧版本返回 {"data": [...]} 的情况。
            if isinstance(raw, dict):
                raw = raw.get("data", [])
            candidates = [dict(row) for row in (raw or []) if isinstance(row, Mapping)]
            candidates.sort(key=lambda r: str(r.get("id") or ""))
            fresh: list[dict] = []
            for row in candidates:
                rid = str(row.get("id") or "")
                if not rid or rid in seen:
                    continue
                if last_id is not None and not (rid > last_id):
                    continue
                fresh.append(row)
            page = fresh[:batch]
            if not page:
                break
            for row in page:
                seen.add(str(row["id"]))
                collected.append(row)
            new_last = str(page[-1].get("id") or "")
            if not new_last or new_last == last_id:
                break  # 游标未推进，防止死循环
            last_id = new_last
            if len(fresh) < batch:
                break  # 候选不足一页 → 数据已取尽（恰好一页时再翻一页确认）
        else:
            # while 条件因累计达到 limit 而退出：可能仍有未取回的数据
            truncated = True

        if truncated or len(collected) >= limit:
            logger.warning("BM25 语料达到上限 %s，索引可能不完整", limit)
        return collected[:limit]

    def count(self) -> int:
        """当前集合行数；集合不存在返回 0。"""
        client = self._get_client()
        if not client.has_collection(self._collection):
            return 0
        try:
            stats = client.get_collection_stats(self._collection)
            return int(stats.get("row_count", 0))
        except Exception as exc:
            logger.warning("Milvus 统计失败: %s", type(exc).__name__)
            raise ServiceUnavailableError() from None

    def count_by_source(self, source: str) -> int:
        """按 ``source_name`` 统计库内实际行数（修复 6 一致性校验）。

        用 ``count(*)`` 聚合查询而非全量取回，避免大知识库下的内存与 limit 问题；
        集合不存在返回 0；异常统一包装为 ``ServiceUnavailableError``。
        """
        client = self._get_client()
        if not client.has_collection(self._collection):
            return 0
        expr = f"source_name == {json.dumps(str(source), ensure_ascii=False)}"
        try:
            raw = client.query(
                collection_name=self._collection,
                filter=expr,
                output_fields=["count(*)"],
                limit=1,
            )
        except Exception as exc:
            logger.warning("Milvus 按来源统计失败: %s", type(exc).__name__)
            raise ServiceUnavailableError() from None
        if isinstance(raw, dict):
            raw = raw.get("data", [])
        for row in raw or []:
            if isinstance(row, Mapping):
                return int(row.get("count(*)", 0))
        return 0

    def drop_collection(self) -> None:
        client = self._get_client()
        if client.has_collection(self._collection):
            client.drop_collection(self._collection)

    def ping(self) -> bool:
        """健康检查（FR-030）；任何异常返回 False，不抛未包装异常（12.1）。"""
        try:
            # 赋值给 _ 是为了规避 pymilvus 对 list_collections 的异步误标注
            # （运行期该方法是同步的，直接调用不会执行协程）。语义不变。
            _ = self._get_client().list_collections()
            return True
        except Exception as exc:
            logger.warning("Milvus ping 失败: %s", type(exc).__name__)
            return False

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None


def probe_sparse_vector_support() -> dict:
    """实测 Milvus Lite 稀疏向量能力（schema / insert / index / search 全链路）。

    结论写入 S2 报告；**不改变 S3 方案** —— 已确认 S3 采用
    「Milvus 稠密 + 应用层 BM25 → RRF 融合」，端口不变。
    """
    result: dict[str, Any] = {
        "supported": False,
        "schema": False,
        "insert": False,
        "index": False,
        "search": False,
        "detail": "",
    }
    db_path = Path(tempfile.gettempdir()) / f"s2_sparse_probe_{os.getpid()}_{uuid.uuid4().hex[:8]}.db"
    client: MilvusClient | None = None
    try:
        client = MilvusClient(uri=str(db_path))
        schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
        schema.add_field("id", DataType.VARCHAR, max_length=64, is_primary=True)
        schema.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)
        schema.add_field("dense", DataType.FLOAT_VECTOR, dim=4)
        client.create_collection("sparse_probe", schema=schema)
        result["schema"] = True
        client.insert(
            "sparse_probe",
            [
                {"id": "1", "sparse": {1: 0.5, 7: 1.2}, "dense": [0.1, 0.2, 0.3, 0.4]},
                {"id": "2", "sparse": {2: 0.9}, "dense": [0.9, 0.1, 0.1, 0.1]},
            ],
        )
        result["insert"] = True
        index_params = client.prepare_index_params()
        index_params.add_index(
            field_name="dense", index_type="AUTOINDEX", metric_type="COSINE"
        )
        index_params.add_index(
            field_name="sparse", index_type="SPARSE_INVERTED_INDEX", metric_type="IP"
        )
        client.create_index("sparse_probe", index_params=index_params)
        result["index"] = True
        client.load_collection("sparse_probe")
        hits = client.search(
            "sparse_probe",
            data=[{1: 0.5}],
            anns_field="sparse",
            limit=2,
            output_fields=["id"],
        )
        result["search"] = bool(hits and hits[0])
        result["supported"] = all(
            result[k] for k in ("schema", "insert", "index", "search")
        )
    except Exception as exc:
        result["detail"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        for leftover in db_path.parent.glob(db_path.stem + "*"):
            try:
                leftover.unlink()
            except Exception:
                pass
    return result


__all__ = ["MilvusLiteStore", "probe_sparse_vector_support", "DEFAULT_DIMENSION"]

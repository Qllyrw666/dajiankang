"""Neo4j 只读客户端（S2-1）。

双重只读保证：
1. 事务层面：所有会话使用 ``neo4j.READ_ACCESS``（只读模式），服务端会拒绝任何写操作；
2. 调用层面：写语句黑名单在发送前快速拒绝，且不向调用方泄露内部错误。

说明：黑名单**不直接复用** ``domain.rules.DESTRUCTIVE_PATTERNS``。后者是面向
「用户自然语言输入」的安全规则，包含 ``db.`` / ``--`` / ``;`` 等模式，会误伤
``CALL db.labels()`` 这类只读元数据查询。这里针对内部 Cypher 单独定义写操作模式。
"""

from __future__ import annotations

import re
from typing import Any, Mapping

from neo4j import READ_ACCESS, Driver, GraphDatabase, Query

from config.logging_config import get_logger
from config.settings import Settings, get_settings

from .errors import ServiceUnavailableError, UnsafeQueryError

logger = get_logger(__name__)

# 内部 Cypher 写操作子句：出现在子句起始处，后跟标识符 / 括号 / 关键字。
_WRITE_CYPHER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[\s;])(?:create|merge|drop|detach\s+delete|delete|remove)\s+\S", re.I),
    re.compile(r"\bset\s+[\w.\"'\[\]]+\s*=", re.I),
    re.compile(r"\bload\s+csv\b", re.I),
    re.compile(r"\b(?:dbms|apoc)\s*\.", re.I),
)


class Neo4jReadOnlyClient:
    """知识图谱只读访问器。构造不触发连接，首次 query/ping 时懒连接。"""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        uri: str | None = None,
        database: str | None = None,
        connection_timeout: float | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._uri = uri or self._settings.neo4j_uri
        self._database = database or self._settings.neo4j_database
        self._connection_timeout = (
            connection_timeout
            if connection_timeout is not None
            else self._settings.neo4j_query_timeout_seconds
        )
        self._driver: Driver | None = None

    @property
    def database(self) -> str:
        return self._database

    def __enter__(self) -> "Neo4jReadOnlyClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _get_driver(self) -> Driver:
        if self._driver is None:
            try:
                self._driver = GraphDatabase.driver(
                    self._uri,
                    auth=(
                        self._settings.neo4j_username,
                        self._settings.neo4j_password.get_secret_value(),
                    ),
                    connection_timeout=self._connection_timeout,
                )
            except Exception as exc:  # 不向外泄露驱动内部错误
                logger.warning("Neo4j driver 创建失败: %s", type(exc).__name__)
                raise ServiceUnavailableError() from None
        return self._driver

    @classmethod
    def assert_read_only(cls, cypher: str) -> None:
        """校验语句为只读；拒绝时抛 UnsafeQueryError（用户可见固定提示）。"""
        if not cypher or not cypher.strip():
            raise UnsafeQueryError("查询语句为空，系统已拒绝执行。")
        for pattern in _WRITE_CYPHER_PATTERNS:
            if pattern.search(cypher):
                logger.warning("拦截非只读 Cypher（pattern=%s）", pattern.pattern[:40])
                raise UnsafeQueryError()
        if len(cypher) > 20_000:
            raise UnsafeQueryError("查询语句过长，系统已拒绝执行。")

    def query(
        self,
        cypher: str,
        parameters: Mapping[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> list[dict]:
        """执行只读查询，返回 dict 列表；失败统一包装为 ServiceUnavailableError。"""
        self.assert_read_only(cypher)
        effective_timeout = timeout if timeout is not None else self._settings.neo4j_query_timeout_seconds
        try:
            driver = self._get_driver()
            with driver.session(
                database=self._database,
                default_access_mode=READ_ACCESS,
            ) as session:
                # 用 Query 包裹：既满足驱动对「非字面量查询」的类型要求，
                # 也让查询文本与参数保持分离（参数仍走 dict，不拼接）。
                # 上面已通过 assert_read_only 白名单校验，且实体名全部走参数绑定；
                # 驱动把 Query 文本标注为 LiteralString 只是防拼接的静态提示。
                result = session.run(
                    Query(cypher),  # type: ignore[arg-type]
                    dict(parameters or {}),
                    timeout=effective_timeout,
                )
                return [record.data() for record in result]
        except UnsafeQueryError:
            raise
        except Exception as exc:
            logger.warning("Neo4j 查询失败: %s", type(exc).__name__)
            raise ServiceUnavailableError() from None

    def ping(self) -> bool:
        """健康检查（FR-030）。任何异常都返回 False，不抛未包装异常（12.1）。"""
        try:
            self._get_driver().verify_connectivity()
            return True
        except Exception as exc:
            logger.warning("Neo4j ping 失败: %s", type(exc).__name__)
            return False

    def node_count(self) -> int:
        """节点总数，用于探查前后零写入校验。"""
        rows = self.query("MATCH (n) RETURN count(n) AS c")
        return int(rows[0]["c"])

    def close(self) -> None:
        if self._driver is not None:
            try:
                self._driver.close()
            except Exception:
                pass
            self._driver = None


__all__ = ["Neo4jReadOnlyClient", "_WRITE_CYPHER_PATTERNS"]

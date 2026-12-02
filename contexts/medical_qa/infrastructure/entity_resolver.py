"""S4：运行时图谱实体解析器（不新增词典数据文件）。

职责：把自然语言问题里出现的大健康对象对齐到图谱的 5 类标签，产出
``HealthEntity`` 候选（``entity_hints``），交给 ``RuleBasedIntentRecognizer``
完成意图判定 —— 这是 domain/services.py 里预留的 S4 注入点，端口签名不变。

实现方式（用户已确认「运行时查图谱」）：
- 首次调用时按白名单常量 Cypher 从真实图谱读回各标签名称（只读、零参数），
  进程内缓存名称表；不落盘、不新增 ``dict/`` 数据文件；
- Python 侧做 NFKC 归一化后的子串匹配（与 ``Question``/``HealthEntity`` 的
  归一化口径一致），因此用户写半角、图谱存全角也能识别；
- 返回**图谱中的原始名称**构造的实体；若名称含全角字符，``HealthEntity``
  会归一化为半角，``Neo4jKnowledgeGraphAdapter`` 的「原始名称反查兜底」
  会在查询时还原，链路闭环；
- 名称读取失败只记日志并返回空 hints（实体识别是增强能力，不阻塞问答；
  真正的依赖故障由适配器的 ``ServiceUnavailableError`` 交给 S5 降级链）。
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping

from config.logging_config import get_logger

from contexts.medical_qa.domain.enums import EntityType
from contexts.medical_qa.domain.value_objects import HealthEntity, Question

from .errors import InfrastructureError
from .neo4j_client import Neo4jReadOnlyClient

logger = get_logger(__name__)

__all__ = [
    "GraphEntityResolver",
    "LABEL_ENTITY_TYPES",
    "ALL_NAMES_CYPHERS",
]

# 只解析 18 类固定问答涉及的 5 类主体；Department / Producer 不在范围内。
# 值：(实体类型, 同长度时的优先级，越小越优先)
LABEL_ENTITY_TYPES: dict[str, tuple[EntityType, int]] = {
    "Disease": (EntityType.DISEASE, 0),
    "Symptom": (EntityType.SYMPTOM, 1),
    "Drug": (EntityType.DRUG, 2),
    "Food": (EntityType.FOOD, 3),
    "Check": (EntityType.EXAM, 4),
}

# 白名单常量 Cypher：标签是模块级常量，不接受用户输入；无参数、只读。
ALL_NAMES_CYPHERS: dict[str, str] = {
    label: f"MATCH (n:{label}) RETURN DISTINCT n.name AS name LIMIT 30000"
    for label in LABEL_ENTITY_TYPES
}

_MIN_NAME_LENGTH = 2
_DEFAULT_MAX_HITS = 5


def _nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").strip()


class GraphEntityResolver:
    """图谱实体解析器；构造不触发连接，首次 ``resolve`` 才读名称表。"""

    def __init__(
        self,
        client: Neo4jReadOnlyClient | None = None,
        *,
        max_hits: int = _DEFAULT_MAX_HITS,
    ) -> None:
        self._client = client or Neo4jReadOnlyClient()
        self._max_hits = max(1, int(max_hits))
        self._names_cache: dict[str, tuple[str, ...]] | None = None

    @property
    def client(self) -> Neo4jReadOnlyClient:
        """底层只读客户端（可能由组合根与图谱适配器共享）；本类**不负责关闭**。"""
        return self._client

    def _all_names(self) -> dict[str, tuple[str, ...]]:
        """首次读回 5 类名称并缓存；任何失败都退化为空名称表。"""
        if self._names_cache is not None:
            return self._names_cache
        result: dict[str, tuple[str, ...]] = {}
        try:
            for label, cypher in ALL_NAMES_CYPHERS.items():
                rows = self._client.query(cypher)
                result[label] = tuple(
                    row["name"]
                    for row in rows
                    if isinstance(row, Mapping) and isinstance(row.get("name"), str)
                )
        except InfrastructureError:
            logger.warning("图谱实体名称读取失败，本次不做实体识别增强")
            result = {label: () for label in ALL_NAMES_CYPHERS}
        self._names_cache = result
        return result

    def resolve(self, question: Question | str) -> tuple[HealthEntity, ...]:
        """返回按「匹配名称长度降序 → 标签优先级」排列的实体候选。"""
        text = question.normalized if isinstance(question, Question) else _nfkc(str(question or ""))
        if not text:
            return ()

        hits: list[tuple[int, int, str, EntityType]] = []
        for label, (entity_type, priority) in LABEL_ENTITY_TYPES.items():
            for graph_name in self._all_names().get(label, ()):
                normalized = _nfkc(graph_name)
                if len(normalized) >= _MIN_NAME_LENGTH and normalized in text:
                    hits.append((len(normalized), priority, graph_name, entity_type))

        hits.sort(key=lambda item: (-item[0], item[1]))
        out: list[HealthEntity] = []
        seen: set[tuple[str, EntityType]] = set()
        for _, _, graph_name, entity_type in hits:
            key = (graph_name, entity_type)
            if key in seen:
                continue
            seen.add(key)
            out.append(HealthEntity(graph_name, entity_type))
            if len(out) >= self._max_hits:
                break
        return tuple(out)

    def clear_cache(self) -> None:
        """供测试或图谱名称变更后显式失效（不自动 TTL）。"""
        self._names_cache = None

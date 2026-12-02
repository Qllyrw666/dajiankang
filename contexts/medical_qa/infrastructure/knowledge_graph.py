"""S4：``KnowledgeGraphPort`` 的 Neo4j 只读实现。

职责边界（用户已确认的「核心能力层」）：
- 只做 ``Intent → 白名单 Cypher → list[Evidence]``，**不调用 LLM、不生成最终回答**；
- 空结果返回 ``[]``（10.3 无依据降级：绝不编造内容，提示文案由 S5 降级链生成）；
- 非 18 类固定问答（OPEN_QUESTION / DIRECT_ANSWER / REJECTED / UNKNOWN）直接返回 ``[]``；
- 依赖故障由 ``Neo4jReadOnlyClient`` 统一包装为 ``ServiceUnavailableError`` 并**向上传播**，
  S4 不吞异常，避免把「服务不可用」误判成「无依据」（12.1 / FR-027 由 S5 降级链处理）。

安全：
- 实体名只作为 ``$name`` 参数传入，不拼接 Cypher；``$limit`` 亦参数化；
- 额外的实体名校验是**纵深防御**（参数化才是主保障），拒绝注释/语句分隔/引号类输入；
- 不向 Evidence 写入 URI、口令、Cypher 语句、堆栈或内部模块名。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from typing import Any

from config.logging_config import get_logger
from config.settings import Settings

from contexts.medical_qa.domain.enums import SourceType
from contexts.medical_qa.domain.value_objects import Evidence, Intent

from .cypher_templates import CypherTemplate, template_for
from .errors import InfrastructureError
from .neo4j_client import Neo4jReadOnlyClient

logger = get_logger(__name__)

__all__ = [
    "Neo4jKnowledgeGraphAdapter",
    "MAX_RESULT_LIMIT",
    "UNSAFE_ENTITY_TOKENS",
    "NAME_LOOKUP_CYPHERS",
]

MAX_RESULT_LIMIT = 100
MIN_RESULT_LIMIT = 1
_NAME_LOOKUP_LIMIT = 200

# 归一化差异兜底（实测确认）：domain 的 HealthEntity/Question 用 NFKC 归一化，
# 会把「（」→「(」，而图谱存的是全角名（如「血管性血友病因子抗原（vWF:,Ag）」），
# 精确匹配因此落空。落空时按白名单标签反查原始名称，再用原始名重试同一模板。
# 标签只取自 CYPHER_TEMPLATES[].subject_label（常量），fragment / limit 均参数化。
NAME_LOOKUP_CYPHERS: dict[str, str] = {
    label: (
        f"MATCH (n:{label}) WHERE n.name CONTAINS $fragment "
        "RETURN DISTINCT n.name AS name LIMIT $limit"
    )
    for label in ("Disease", "Symptom", "Food", "Drug", "Check")
}
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")


def _first_cjk_run(text: str) -> str:
    """取第一个连续中文片段，作为反查的 CONTAINS 片段（避开括号差异）。"""
    match = _CJK_RUN.search(text)
    return match.group(0) if match else ""

# 纵深防御：实体名里出现这些片段即视为可疑输入，直接返回空结果。
# 真实图谱名称可含括号 / 冒号 / 逗号 / 顿号，故不拦截这些字符。
UNSAFE_ENTITY_TOKENS: tuple[str, ...] = (
    ";", "--", "/*", "*/", "//", "\n", "\r", "\t",
    "'", '"', "`", "\\",
)

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PLACEHOLDERS = frozenset({"", "—", "–", "-", "－", "N/A", "n/a"})


def _normalize(value: str) -> str:
    text = unicodedata.normalize("NFKC", value or "")
    return _CONTROL_CHARS.sub(" ", text).strip()


def _safe_entity_name(raw: str) -> str:
    """校验实体名；可疑或为空时返回空串（调用方据此返回 []）。"""
    name = _normalize(raw)
    if not name or len(name) > 100:
        return ""
    if any(token in name for token in UNSAFE_ENTITY_TOKENS):
        logger.warning("拦截可疑图谱实体名（长度=%s）", len(name))
        return ""
    return name


def _effective_limit(limit: int) -> int:
    try:
        value = int(limit)
    except (TypeError, ValueError):
        value = 10
    return max(MIN_RESULT_LIMIT, min(value, MAX_RESULT_LIMIT))


def _flatten(value: Any) -> Iterable[Any]:
    """把标量或 list（如 ``cure_way``）统一摊平为可迭代元素。"""
    if value is None:
        return ()
    if isinstance(value, (list, tuple, set, frozenset)):
        return value
    return (value,)


def _clean_content(value: Any) -> str:
    if isinstance(value, str):
        text = _normalize(value)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        text = str(value)
    else:
        text = _normalize(str(value))
    return "" if text in _PLACEHOLDERS else text


class Neo4jKnowledgeGraphAdapter:
    """``KnowledgeGraphPort`` 适配器；构造不触发连接（懒连接）。"""

    def __init__(
        self,
        client: Neo4jReadOnlyClient | None = None,
        *,
        settings: Settings | None = None,
    ) -> None:
        self._owns_client = client is None
        self._client = client or Neo4jReadOnlyClient(settings=settings)

    def __enter__(self) -> "Neo4jKnowledgeGraphAdapter":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def client(self) -> Neo4jReadOnlyClient:
        return self._client

    def query(self, intent: Intent, limit: int = 10) -> list[Evidence]:
        """按 18 类固定意图查询图谱；只读、参数化、空结果返回 []。"""
        template = template_for(intent.query_type)
        if template is None:
            return []

        name = _safe_entity_name(intent.subject.name)
        if not name:
            return []

        effective = _effective_limit(limit)
        query_name = name
        rows = self._client.query(
            template.cypher,
            {"name": query_name, "limit": effective},
        )
        if not rows:
            # 归一化差异兜底：图谱可能存全角名，而 HealthEntity 已 NFKC 成半角。
            original = self._resolve_original_name(template.subject_label, query_name)
            if original and original != query_name:
                query_name = original
                rows = self._client.query(
                    template.cypher,
                    {"name": query_name, "limit": effective},
                )
        return self._to_evidence(rows, intent, template, query_name, effective)

    def _resolve_original_name(self, label: str, normalized_name: str) -> str | None:
        """用白名单标签常量反查图谱原始名称；反查失败不影响主流程（返回无依据）。"""
        cypher = NAME_LOOKUP_CYPHERS.get(label)
        if cypher is None:
            return None
        fragment = _first_cjk_run(normalized_name) or normalized_name[:8]
        if not fragment:
            return None
        try:
            rows = self._client.query(
                cypher,
                {"fragment": fragment, "limit": _NAME_LOOKUP_LIMIT},
            )
        except InfrastructureError:
            logger.warning("图谱名称反查失败（标签=%s）", label)
            return None
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            candidate = row.get("name")
            if isinstance(candidate, str) and _normalize(candidate) == normalized_name:
                return candidate
        return None

    def ping(self) -> bool:
        """健康检查（FR-030）；异常由客户端吞掉并返回 False。"""
        return self._client.ping()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    @staticmethod
    def _to_evidence(
        rows: list[dict],
        intent: Intent,
        template: CypherTemplate,
        entity_name: str,
        limit: int,
    ) -> list[Evidence]:
        """结果行 → Evidence；list 属性展开、占位符过滤、按内容去重（P4 重名）。"""
        contents: list[str] = []
        seen: set[str] = set()
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            for item in _flatten(row.get("value")):
                content = _clean_content(item)
                if not content or content in seen:
                    continue
                seen.add(content)
                contents.append(content)
                if len(contents) >= limit:
                    break
            if len(contents) >= limit:
                break

        # 只保留可追溯且不敏感的信息（不含 URI / 口令 / Cypher / 模块名）
        metadata: dict[str, Any] = {
            "query_type": intent.query_type.value,
            "entity": entity_name,
            "entity_type": intent.subject.type.value,
            "subject_label": template.subject_label,
            "locator": template.locator,
        }
        source_name = f"知识图谱/{template.subject_label}"
        return [
            Evidence(
                content=content,
                source_type=SourceType.KNOWLEDGE_GRAPH,
                source_name=source_name,
                locator=template.locator,
                score=1.0,
                metadata=metadata,
            )
            for content in contents
        ]

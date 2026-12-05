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

import math
import re
import time
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from config.logging_config import get_logger
from config.settings import Settings

from contexts.medical_qa.domain.enums import EntityType, SourceType
from contexts.medical_qa.domain.facets import (
    FACETS,
    FACET_PROPERTIES,
    FACET_RELATIONS,
)
from contexts.medical_qa.domain.relations import (
    FACET_OF_RELATION,
    NODE_LABELS,
    RELATION_CATALOG,
)
from contexts.medical_qa.domain.ranking import (
    COMMON_DISEASE_PRIOR,
    Candidate,
    preselect,
    rank_candidates,
)
from contexts.medical_qa.domain.value_objects import Evidence, HealthEntity, Intent

from .cypher_templates import CypherTemplate, template_for
from .errors import InfrastructureError
from .neo4j_client import Neo4jReadOnlyClient
from .subgraph_queries import (
    CANDIDATE_CYPHER,
    COVERAGE_CYPHER,
    HOP_IN,
    HOP_OUT,
    PROFILE_CYPHER,
    PROPERTY_CYPHER,
    RELATION_LIST_CYPHER,
    RELATION_PREDICATES,
    SUBJECT_LABELS,
)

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

# ---------------- 子图召回参数（v5） ----------------
#: 稀有信息面：可用条数少（多为 1~10 条），且排在 drugs/food 之后会被挤空。
#: 前置 + 保底，保证「就诊科室 / 并发症 / 检查」在开放问答里稳定出现。
_RESERVED_FACETS: tuple[str, ...] = ("department", "complications", "checks")
#: 稀有面各自保底条数
_RESERVED_QUOTA = 2
#: 单个信息面的取用上限（与单条关系的 12 条上限一致）。
#: 不加这条时 drugs 会独占 14 条，把 food 挤到 8 条（实测），
#: 加了之后 food/drugs 各 10~12 条，稀有面仍有保底。
_FACET_MAX = 12
#: 高频面的保底份额（占本轮预算比例，向上取整）。按份额从大到小依次取用，
#: 每面最多取「预算 − 已用 − 后面所有面的保底」，因此最后一面不会被前面吃空。
#: 40 条预算 → drugs 12 / food 10 / symptoms 8：实测糖尿病 food 由 8 条回到 10 条
#: （≥ v1 基线 12 条的 80%），同时 drugs 仍有 12 条、稀有面各 ≥1。
_FACET_SHARE: dict[str, float] = {"drugs": 0.30, "food": 0.25, "symptoms": 0.20}
#: 聚合候选上限：防止超高频症状把整库拉进内存；5000 行 × 2 列 <1MB
_CANDIDATE_LIMIT = 5000
#: 预筛上限：先验必须在这一步介入，否则字典序会先把常见病挤掉
_PRESELECT_LIMIT = 150
#: 画像展开的疾病数（Top N）
_PROFILE_TOP_N = 3
#: 每个疾病每条关系的取值上限
_RELATION_CAP = 6

#: Disease 属性 → 中文谓词
PROPERTY_PREDICATES: dict[str, str] = {
    "desc": "简介",
    "cause": "病因",
    "prevent": "预防",
    "cure_way": "治疗方式",
    "cure_lasttime": "治疗周期",
    "cure_prob": "治愈相关",
    "easy_get": "易感人群",
    # 与关系通道（belongs_to → 就诊科室）区分措辞：两条通道给同一科室时，
    # 证据内容相同会被去重合并，分组展示就少一行口径标注。
    "cure_department": "建议挂号",
}

_PROPERTY_FACETS: dict[str, str] = {
    "desc": "definition",
    "cause": "cause",
    "prevent": "prevention",
    "cure_way": "treatment",
    "cure_lasttime": "treatment",
    "cure_prob": "treatment",
    "easy_get": "susceptible",
    "cure_department": "department",
}

#: 关系 → 信息面（由 ``domain.relations`` 派生，避免与目录两处各写一遍）
_RELATION_FACETS: dict[str, str] = dict(FACET_OF_RELATION)


def facet_of_property(prop: str) -> str:
    return _PROPERTY_FACETS.get(prop, "definition")


def facet_of_relation(rel: str) -> str:
    return _RELATION_FACETS.get(rel, "definition")


def _row_value(row: Any) -> Any:
    return row.get("value") if isinstance(row, Mapping) else None


def _expired(deadline_at: float) -> bool:
    """``deadline_at`` 为 monotonic 绝对秒；``<=0`` 表示不限。"""
    try:
        at = float(deadline_at or 0.0)
    except (TypeError, ValueError):
        return False
    return at > 0 and time.monotonic() >= at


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


def _facet_floors(budget: int) -> dict[str, int]:
    """高频面保底条数：``_FACET_SHARE`` × 本轮预算，向上取整并受单面上限约束。"""
    floors: dict[str, int] = {}
    for facet, share in _FACET_SHARE.items():
        floors[facet] = max(1, min(_FACET_MAX, math.ceil(max(0, budget) * share)))
    return floors


def _facet_floor(facet: str, floors: Mapping[str, int]) -> int:
    """任一面的保底条数：稀有面用固定配额，高频面用份额，其余面不保底。"""
    if facet in _RESERVED_FACETS:
        return _RESERVED_QUOTA
    return floors.get(facet, 0)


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


def _hop_rows(rows: Any) -> tuple[list[str], int]:
    """解析一跳关系查询结果，兼容两种形状。

    - 逐行 ``{"value": name}``：出边模板；
    - 单行 ``{"total": n, "items": [...]}``：入边模板（一条 Cypher 同时返回
      总数与首页，反向问题才能说"共 328 种，列出前 12 种"）。
    """
    values: list[str] = []
    total = 0
    for row in rows or []:
        if not isinstance(row, Mapping):
            continue
        if "items" in row:
            total = max(total, int(row.get("total") or 0))
            for item in _flatten(row.get("items")):
                value = _clean_content(item)
                if value:
                    values.append(value)
            continue
        value = _clean_content(_row_value(row))
        if value:
            values.append(value)
    return values, total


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

    # ---------------- 子图召回（v5 增强层；18 类契约层保持不变） ----------------

    def query_subgraph(
        self,
        *,
        entities: Sequence[HealthEntity],
        facets: Sequence[str],
        hops: int = 2,
        limit: int = 40,
        deadline_at: float = 0.0,
    ) -> list[Evidence]:
        """按「实体 + 信息面」拉取实体周围事实（三元组语义）；空结果返回 ``[]``。

        - 证据 ``metadata["entity"]`` 恒为**根实体**（供指向性判定），
          ``metadata["anchor"]`` 是事实归属节点（如 发热→感冒 的 感冒）；
        - 只走白名单关系与属性，用户输入仅作参数；
        - ``deadline_at``（monotonic 绝对秒，0=不限）到点即返回已得证据。
        """
        wanted = tuple(f for f in facets if f in FACETS)
        if not entities or not wanted:
            return []
        total = max(1, min(int(limit or 40), 200))
        hop_limit = 2 if int(hops or 1) >= 2 else 1
        evidences: list[Evidence] = []
        seen: set[tuple[str, str, str]] = set()

        # 多症状：一次性聚合，按"命中症状数"取交集，避免逐症状各排一套
        symptom_names = [
            _safe_entity_name(e.name)
            for e in entities
            if e.type is EntityType.SYMPTOM and _safe_entity_name(e.name)
        ]
        if len(symptom_names) > 1 and "symptoms" in wanted and not _expired(deadline_at):
            evidences.extend(
                self._ranked_disease_evidence(
                    symptom_names, wanted, hop_limit, deadline_at,
                    budget=total, seen=seen,
                )
            )

        for entity in entities:
            if len(evidences) >= total or _expired(deadline_at):
                break
            if entity.type is EntityType.SYMPTOM and len(symptom_names) > 1:
                continue  # 已由聚合分支处理
            evidences.extend(
                self._entity_subgraph(
                    entity, wanted, hop_limit, deadline_at,
                    budget=total - len(evidences), seen=seen,
                )
            )
        return evidences[:total]

    def _entity_subgraph(
        self,
        entity: HealthEntity,
        wanted: tuple[str, ...],
        hop_limit: int,
        deadline_at: float,
        *,
        budget: int,
        seen: set[tuple[str, str, str]],
    ) -> list[Evidence]:
        name = _safe_entity_name(entity.name)
        label = SUBJECT_LABELS.get(entity.type.value)
        if not name or label is None or budget <= 0:
            return []

        if label == "Symptom" and "symptoms" in wanted:
            return self._ranked_disease_evidence(
                [name], wanted, hop_limit, deadline_at, budget=budget, seen=seen
            )

        out: list[Evidence] = []
        edge_values: list[str] = []
        # 各面保底 + 取用顺序（v6）：
        # 关系面里 drugs / food 各有 2~3 条关系、每条可取 12，单这两个面就能吃掉
        # 全部 40 条预算（实测感冒：drugs 14 + food 16 + symptoms 9 = 44），
        # 导致排在后面的 department / complications / checks 永远是 0 条，
        # 而 food 排在最后时只剩 8 条（< v1 基线 12 条的 80%）。
        # 做法：稀有面**前置**并各保底 _RESERVED_QUOTA 条；高频面按 _FACET_SHARE
        # 从大到小依次取用，每面只取「预算 − 已用 − 后面所有面的保底」，
        # 于是最后一面的份额被提前预留，谁都不会被挤空。
        # 不做全局均分——均分会把 drugs/food 压到 4 条，实测召回率跌到 19%。
        floors = _facet_floors(budget)
        reserved_order = tuple(f for f in _RESERVED_FACETS if f in wanted)
        shared_order = tuple(
            f for f in sorted(_FACET_SHARE, key=lambda f: -_FACET_SHARE[f])
            if f in wanted
        )
        ordered_facets = reserved_order + shared_order + tuple(
            f for f in wanted
            if f not in _RESERVED_FACETS and f not in _FACET_SHARE
        )

        # 1) 属性（只有 Disease 有可读属性）
        if label == "Disease":
            for facet in wanted:
                for prop in FACET_PROPERTIES.get(facet, ()):
                    cypher = PROPERTY_CYPHER.get(prop)
                    if cypher is None or _expired(deadline_at):
                        continue
                    rows = self._client.query(cypher, {"name": name, "limit": 1})
                    for row in rows or []:
                        # 属性可能是 list（cure_way / cure_department）：必须逐项产出证据，
                        # 否则 ``str(['内科','心内科'])`` 会把 Python 字面量塞进 prompt。
                        for raw in _flatten(_row_value(row)):
                            value = _clean_content(raw)
                            if not value:
                                continue
                            item = self._subgraph_evidence(
                                root=name, anchor=name, relation=prop, value=value,
                                hop=1, facet=facet, direction="property",
                                predicate=PROPERTY_PREDICATES.get(prop, prop),
                                path=(name,), seen=seen, score=1.0,
                            )
                            if item is not None:
                                out.append(item)
                    if len(out) >= budget:
                        return out[:budget]

        # 2) 一跳关系（出边或入边）
        for index, facet in enumerate(ordered_facets):
            # 本面可用条数 = 面上限，但要为后面所有面的保底留足预算
            later_floor = sum(
                _facet_floor(f, floors) for f in ordered_facets[index + 1:]
            )
            # 单一面查询（面向检索）没有"面与面抢预算"的问题：全部预算都给这一个面，
            # 否则科室（reserved=2）永远只能列 2 条，而反向问题要"列前 12 条"。
            # 注意：全局 _FACET_MAX / _RESERVED_QUOTA 不变，只改**单面**时的分配规则。
            facet_cap = (
                min(_FACET_MAX, budget - len(out))
                if len(ordered_facets) == 1
                else min(
                    _RESERVED_QUOTA if facet in _RESERVED_FACETS else _FACET_MAX,
                    budget - len(out) - later_floor,
                )
            )
            if facet_cap <= 0:
                continue
            facet_count = 0
            in_totals: dict[str, int] = {}
            for rel in FACET_RELATIONS.get(facet, ()):
                if _expired(deadline_at):
                    return out[:budget]
                if facet_count >= facet_cap:
                    break
                out_key = (label, rel)
                if out_key in HOP_OUT:
                    cypher, direction = HOP_OUT[out_key], "out"
                    predicate = RELATION_PREDICATES[rel][1]
                elif (label, rel) in HOP_IN:
                    cypher, direction = HOP_IN[(label, rel)], "in"
                    # 入边复用**正向**谓词：证据句换成「宾语 谓词 主体」，
                    # 语义即可读（心内科→感冒 产出「感冒 就诊科室 心内科」）。
                    predicate = RELATION_PREDICATES[rel][1]
                else:
                    continue
                rows = self._client.query(
                    cypher, {"name": name, "limit": min(12, budget)}
                )
                values, total = _hop_rows(rows)
                if direction == "in" and total:
                    in_totals[rel] = total
                for value in values:
                    if direction == "in":
                        edge_values.append(value)
                    item = self._subgraph_evidence(
                        root=name, anchor=name, relation=rel, value=value,
                        hop=1, facet=facet, direction=direction,
                        predicate=predicate, path=(name,), seen=seen, score=1.0,
                    )
                    if item is not None:
                        out.append(item)
                        facet_count += 1
                    if len(out) >= budget or facet_count >= facet_cap:
                        break
                if len(out) >= budget:
                    return out[:budget]

            # 反向列表的计数证据：多条关系共用一个面时（如药品两个关系）各自计数会
            # 互相包含、加总没有意义，因此只在「该面只有一条入边关系」时出计数。
            rels = FACET_RELATIONS.get(facet, ())
            if len(rels) == 1 and in_totals and len(out) < budget:
                total = in_totals.get(rels[0], 0)
                shown = sum(
                    1 for item in out
                    if item.metadata.get("facet") == facet
                    and item.metadata.get("direction") == "in"
                )
                if total > shown:
                    # 反向查询返回的是**起点标签**一侧的节点（科室→疾病 拿到的是疾病），
                    # 计数句用 from_label 才是对的。
                    target_label = NODE_LABELS.get(
                        RELATION_CATALOG[rels[0]].from_label, "条目"
                    )
                    out.append(
                        Evidence(
                            content=f"{name} 关联{target_label} 共 {total} 项",
                            source_type=SourceType.KNOWLEDGE_GRAPH,
                            source_name="知识图谱/子图",
                            locator=rels[0],
                            score=1.0,
                            metadata={
                                "entity": name,
                                "anchor": name,
                                "relation": rels[0],
                                "direction": "count",
                                "hop": 1,
                                "facet": facet,
                                "total": total,
                            },
                        )
                    )

        # 3) 二跳：药品/食品/检查 → 关联疾病 → 疾病画像
        if hop_limit >= 2 and label in ("Drug", "Food", "Check") and edge_values:
            out.extend(
                self._disease_profile(
                    list(dict.fromkeys(edge_values))[:3], wanted, root=name,
                    deadline_at=deadline_at, budget=budget - len(out), seen=seen,
                )
            )
        return out[:budget]

    def _ranked_disease_evidence(
        self,
        symptom_names: Sequence[str],
        wanted: tuple[str, ...],
        hop_limit: int,
        deadline_at: float,
        *,
        budget: int,
        seen: set[tuple[str, str, str]],
    ) -> list[Evidence]:
        """症状 → 疾病：候选聚合 → 先验预筛 → 条目完整度 → 全权重排序 → 画像。"""
        if _expired(deadline_at) or budget <= 0:
            return []
        rows = self._client.query(
            CANDIDATE_CYPHER,
            {"names": list(dict.fromkeys(symptom_names)), "limit": _CANDIDATE_LIMIT},
        )
        candidates = [
            Candidate(str(row.get("disease")), int(row.get("hit") or 1))
            for row in rows or []
            if isinstance(row, Mapping) and row.get("disease")
        ]
        if not candidates:
            return []

        # 多症状必须取**严格交集**（2026-12-05 评审 §4.2）：
        # CANDIDATE_CYPHER 是"命中任意一个症状"的并集，hit 只是排序权重；
        # 没有共同疾病时 rank_candidates 会靠"常见病先验 + 条目完整度"把某个病顶上来
        # （实测「反复鼻出血 + 两眼干涩」两症状无共同疾病，并集 top3 是「脑出血」）。
        # 把并集 top3 当"可能疾病"是本项目最不能接受的失败形态，宁可能力变弱。
        expected = len(dict.fromkeys(symptom_names))
        if expected > 1:
            before = len(candidates)
            candidates = [c for c in candidates if c.hit >= expected]
            logger.info(
                "qa_multi_symptom symptoms=%s required_hit=%d candidates=%d kept=%d",
                ",".join(dict.fromkeys(symptom_names)),
                expected,
                before,
                len(candidates),
            )
            if not candidates:
                return []

        preselected = preselect(candidates, COMMON_DISEASE_PRIOR, _PRESELECT_LIMIT)
        coverage: dict[str, int] = {}
        if not _expired(deadline_at):
            for row in self._client.query(
                COVERAGE_CYPHER, {"names": [c.disease for c in preselected]}
            ) or []:
                name = row.get("disease") if isinstance(row, Mapping) else None
                if name:
                    coverage[str(name)] = int(row.get("coverage") or 0)

        ranked = rank_candidates(
            preselected, coverage=coverage, prior=COMMON_DISEASE_PRIOR,
            top_n=_PROFILE_TOP_N,
        )
        root = symptom_names[0]
        out: list[Evidence] = []
        for disease in ranked:
            if len(out) >= budget or _expired(deadline_at):
                break
            item = self._subgraph_evidence(
                root=root, anchor=root, relation="has_symptom", value=disease,
                hop=1, facet="symptoms", direction="in",
                predicate=RELATION_PREDICATES["has_symptom"][1],
                path=(root,), seen=seen, score=1.0,
            )
            if item is not None:
                out.append(item)

        if hop_limit >= 2 and ranked and "symptoms" in wanted:
            out.extend(
                self._disease_profile(
                    ranked, wanted, root=root, deadline_at=deadline_at,
                    budget=max(0, budget - len(out)), seen=seen,
                )
            )
        return out[:budget]

    def _disease_profile(
        self,
        diseases: Sequence[str],
        wanted: tuple[str, ...],
        *,
        root: str,
        deadline_at: float,
        budget: int,
        seen: set[tuple[str, str, str]],
    ) -> list[Evidence]:
        """二跳：批量取 Top 疾病的属性与关系列表（每病每关系封顶）。"""
        names = [d for d in dict.fromkeys(diseases) if d][: _PROFILE_TOP_N]
        if not names or budget <= 0:
            return []
        out: list[Evidence] = []

        # 属性（definition/cause/prevention/treatment/susceptible）
        wanted_props = tuple(
            dict.fromkeys(
                prop
                for facet in wanted
                for prop in FACET_PROPERTIES.get(facet, ())
            )
        )
        if wanted_props and not _expired(deadline_at):
            for row in self._client.query(PROFILE_CYPHER, {"names": names}) or []:
                disease = row.get("disease") if isinstance(row, Mapping) else None
                if not disease:
                    continue
                for prop in wanted_props:
                    value = _clean_content(row.get(prop))
                    if not value:
                        continue
                    item = self._subgraph_evidence(
                        root=root, anchor=str(disease), relation=prop, value=value,
                        hop=2, facet=facet_of_property(prop), direction="property",
                        predicate=PROPERTY_PREDICATES.get(prop, prop),
                        path=(root, str(disease)), seen=seen, score=0.9,
                    )
                    if item is not None:
                        out.append(item)

        # 关系列表（症状/药品/食物/检查）
        wanted_rels = tuple(
            dict.fromkeys(
                rel
                for facet in wanted
                for rel in FACET_RELATIONS.get(facet, ())
                if rel in RELATION_LIST_CYPHER
            )
        )
        for rel in wanted_rels:
            if _expired(deadline_at) or len(out) >= budget:
                break
            cypher = RELATION_LIST_CYPHER[rel]
            facet = facet_of_relation(rel)
            rows = self._client.query(
                cypher, {"names": names, "cap": _RELATION_CAP}
            )
            for row in rows or []:
                disease = row.get("disease") if isinstance(row, Mapping) else None
                if not disease:
                    continue
                for value in (row.get("items") or [])[:_RELATION_CAP]:
                    cleaned = _clean_content(value)
                    if not cleaned:
                        continue
                    item = self._subgraph_evidence(
                        root=root, anchor=str(disease), relation=rel, value=cleaned,
                        hop=2, facet=facet, direction="out",
                        predicate=RELATION_PREDICATES[rel][1],
                        path=(root, str(disease)), seen=seen, score=0.8,
                    )
                    if item is not None:
                        out.append(item)
                    if len(out) >= budget:
                        break
        return out[:budget]

    @staticmethod
    def _subgraph_evidence(
        *,
        root: str,
        anchor: str,
        relation: str,
        value: str,
        hop: int,
        facet: str,
        direction: str,
        predicate: str,
        path: Sequence[str],
        seen: set[tuple[str, str, str]],
        score: float,
    ) -> Evidence | None:
        key = (anchor, relation, value)
        if key in seen:
            return None
        seen.add(key)
        # 让模型读到可成句的事实，而不是裸词条：
        # - 出边 / 属性：主体 → 谓词 → 宾语（``感冒 常用药物 阿莫西林``）；
        # - 入边一跳：宾语 → 谓词 → 主体（``感冒 就诊科室 心内科``，主语是真实疾病）；
        # - 二跳：主语换成事实归属节点（画像条目的正常语序）。
        if hop == 1 and direction == "in":
            content = f"{value} {predicate} {root}"
        else:
            subject = root if hop == 1 else anchor
            content = f"{subject} {predicate} {value}"
        return Evidence(
            content=content,
            source_type=SourceType.KNOWLEDGE_GRAPH,
            source_name="知识图谱/子图",
            locator=relation,
            score=float(score),
            metadata={
                # 跨模块契约键：指向性判定依赖它，必须是根实体
                "entity": root,
                "anchor": anchor,
                "relation": relation,
                # 宾语原值：分组展示（建议挂号 / 图谱科室）直接用它，不必拆 content
                "value": value,
                "direction": direction,
                "hop": hop,
                "facet": facet,
                "path": list(path),
            },
        )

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

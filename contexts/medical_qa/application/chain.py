"""S8a：组合链执行器（应用层，只调端口，不碰任何基础设施实现）。

与"新增 Cypher 模板"方案的区别（v4 定稿）：
- 现有 18 个模板里已经同时有正向与反向（``DISEASE_DRUGS`` / ``DRUG_DISEASES`` /
  ``DISEASE_COMPLICATION`` / ``DISEASE_SYMPTOMS``），链 = **串行调用两次模板**，
  因此不需要第 19 条模板（``cypher_templates`` 有"恰好 18 条"的模块级 raise 守护）；
- 链 3（症状→疾病→科室）没有对应 QueryType，走 ``SubgraphKnowledgePort`` 的
  ``department`` 面向；端口未注入时**整条链不成立**，返回 unavailable 而不是空结果，
  避免"能力存在但永远查不到"的假象。

三条硬约束（v4 评审结论，违反即演示失败）：
1. ``metadata["entity"]`` 必须是**根实体**，否则 ``evidence_targets_subject`` 判否
   → 回答被标 ``insufficient_evidence``（模板证据的 entity 是**第二跳的药名**）；
2. 第二跳 ``score`` 必须递减（1.0 → 0.85），否则 ``bundle.top()`` 被第二跳淹没；
3. 根实体自身必须从第二跳结果里剔除（"感冒的药还能治感冒"）。
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

from config.logging_config import get_logger

from contexts.medical_qa.application.chain_rules import (
    CHAIN_COMPLICATION_SYMPTOMS,
    CHAIN_DRUG_TO_OTHER_DISEASES,
    CHAIN_SYMPTOM_DISEASE_DEPARTMENT,
)
from contexts.medical_qa.domain.enums import (
    EntityType,
    QueryType,
    SourceType,
)
from contexts.medical_qa.domain.value_objects import (
    Evidence,
    EvidenceBundle,
    HealthEntity,
    Intent,
)

logger = get_logger(__name__)

__all__ = ["ChainSpec", "ChainOutcome", "CHAIN_SPECS", "run_chain", "chain_available"]


@dataclass(frozen=True)
class ChainSpec:
    """一条链的声明：两跳类型 + 展示用语（全部为封闭常量）。"""

    key: str
    hop1_type: QueryType
    hop1_noun: str
    mid_type: EntityType
    mid_noun: str
    target_phrase: str
    locator: str
    source_label: str
    hop2_type: QueryType | None = None
    hop2_facet: str = ""


#: 严格枚举：不对 LLM / 用户开放"任意关系组合"（10 条关系、方向不对称，
#: 放开组合必然出现非法请求，还得在工具里再写一层校验）。
CHAIN_SPECS: dict[str, ChainSpec] = {
    CHAIN_DRUG_TO_OTHER_DISEASES: ChainSpec(
        key=CHAIN_DRUG_TO_OTHER_DISEASES,
        hop1_type=QueryType.DISEASE_DRUGS,
        hop1_noun="常用药",
        mid_type=EntityType.DRUG,
        mid_noun="常用药",
        target_phrase="还可用于",
        hop2_type=QueryType.DRUG_DISEASES,
        locator="command_drug|recommand_drug",
        source_label="组合链/药品→疾病",
    ),
    CHAIN_COMPLICATION_SYMPTOMS: ChainSpec(
        key=CHAIN_COMPLICATION_SYMPTOMS,
        hop1_type=QueryType.DISEASE_COMPLICATION,
        hop1_noun="并发症",
        mid_type=EntityType.DISEASE,
        mid_noun="并发症",
        target_phrase="常见症状包括",
        hop2_type=QueryType.DISEASE_SYMPTOMS,
        locator="acompany_with",
        source_label="组合链/并发症→症状",
    ),
    CHAIN_SYMPTOM_DISEASE_DEPARTMENT: ChainSpec(
        key=CHAIN_SYMPTOM_DISEASE_DEPARTMENT,
        hop1_type=QueryType.SYMPTOM_DISEASES,
        hop1_noun="相关疾病",
        mid_type=EntityType.DISEASE,
        mid_noun="疑似疾病",
        target_phrase="建议就诊科室",
        hop2_type=None,
        hop2_facet="department",
        locator="belongs_to",
        source_label="组合链/症状→疾病→科室",
    ),
}


@dataclass
class ChainOutcome:
    """链的执行结果；``partial`` 与 ``empty`` 由调用方决定话术与状态。"""

    key: str = ""
    evidence: EvidenceBundle = None  # type: ignore[assignment]
    mids: tuple[str, ...] = ()
    partial: bool = False
    empty: bool = True
    unavailable: bool = False
    failed_hops: int = 0

    def __post_init__(self) -> None:
        if self.evidence is None:
            self.evidence = EvidenceBundle()


def chain_available(deps: object, key: str) -> bool:
    """该链在当前装配下是否成立（链 3 依赖 ``kg_subgraph`` 端口）。"""
    spec = CHAIN_SPECS.get((key or "").strip())
    if spec is None:
        return False
    if spec.hop2_facet:
        return getattr(deps, "kg_subgraph", None) is not None
    return True


def _norm(value: str) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip()


def _names(items: list[Evidence], *, limit: int) -> list[str]:
    """从模板证据里取裸词条（模板 content 就是实体名），归一化后去重。"""
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        name = _norm(item.content)
        # 单字符多半是脏数据（实测「高血压」首跳出现罗马数字「Ⅰ」），直接丢弃
        if not name or len(name) < 2 or name in seen:
            continue
        seen.add(name)
        out.append(name)
        if len(out) >= limit:
            break
    return out


def run_chain(
    deps: object,
    key: str,
    subject: HealthEntity,
    *,
    deadline_at: float = 0.0,
) -> ChainOutcome:
    """执行一条链；单跳失败不外抛（由调用方决定降级），只记录 ``failed_hops``。

    ``deps`` 为 ``QADependencies``（此处不 import，避免与 state 循环依赖）。
    """
    spec = CHAIN_SPECS.get((key or "").strip())
    root = _norm(subject.name)
    if spec is None or not root:
        return ChainOutcome(key=key, empty=True)
    if spec.hop2_facet and getattr(deps, "kg_subgraph", None) is None:
        # 端口未注入 = 该能力不存在，不要把"没接线"伪装成"没查到"
        return ChainOutcome(key=key, unavailable=True)

    outcome = ChainOutcome(key=key)
    hop1_limit = max(1, int(getattr(deps, "chain_hop1_limit", 6)))
    top_n = max(1, int(getattr(deps, "chain_top_n", 2)))
    per_mid = max(1, int(getattr(deps, "chain_per_mid", 5)))
    max_items = max(1, int(getattr(deps, "chain_evidence_max", 12)))

    # ---- 第一跳：18 类模板（多取 1 条用于判断"还有更多"）----
    try:
        first = deps.kg.query(
            Intent(spec.hop1_type, subject), limit=hop1_limit + 1
        )
    except Exception as exc:  # noqa: BLE001 - 由上层转成降级原因
        logger.warning("组合链第一跳失败 key=%s: %s", key, type(exc).__name__)
        outcome.failed_hops = 1
        return outcome

    root_names = {_norm(subject.name), *(_norm(a) for a in subject.aliases if _norm(a))}
    mids = [name for name in _names(first, limit=hop1_limit + 1) if name not in root_names][
        :hop1_limit
    ]
    if not mids:
        outcome.empty = True
        outcome.partial = False
        return outcome

    evidence = EvidenceBundle()
    evidence.add(
        Evidence(
            content=(
                f"「{root}」的{spec.hop1_noun}（图谱命中的前 {len(mids)} 项）："
                + "、".join(mids)
                + "。"
            ),
            source_type=SourceType.KNOWLEDGE_GRAPH,
            source_name=spec.source_label,
            locator=spec.locator,
            score=1.0,
            metadata={
                "entity": root,
                "anchor": root,
                "chain": key,
                "hop": 1,
                "mid_count": len(mids),
            },
        )
    )

    # ---- 第二跳：逐中间实体查询（输入来自第一跳输出）----
    produced = 0
    for mid in mids[:top_n]:
        if deadline_at and _expired(deadline_at):
            break
        try:
            targets, raw = _second_hop(deps, spec, root, mid, per_mid, deadline_at)
        except Exception as exc:  # noqa: BLE001 - 单个中间实体失败不拖垮整条链
            outcome.failed_hops += 1
            logger.warning(
                "组合链第二跳失败 key=%s mid=%s: %s", key, mid, type(exc).__name__
            )
            continue
        if not targets and not raw:
            continue
        produced += 1
        if raw is not None:
            # 子图证据已是完整句（含根实体），只改 metadata 归属
            for item in raw[:per_mid]:
                evidence.add(_rebase(item, root=root, mid=mid, key=key))
        else:
            evidence.add(
                Evidence(
                    content=(
                        f"「{root}」的{spec.mid_noun}「{mid}」，"
                        f"{spec.target_phrase}：" + "、".join(targets) + "。"
                    ),
                    source_type=SourceType.KNOWLEDGE_GRAPH,
                    source_name=spec.source_label,
                    locator=spec.locator,
                    # 第二跳必须比第一跳低：否则 bundle.top() 只剩第二跳
                    score=0.85,
                    metadata={
                        "entity": root,
                        "anchor": mid,
                        "chain": key,
                        "hop": 2,
                        "target_count": len(targets),
                    },
                )
            )
        if len(evidence) >= max_items:
            break

    trimmed = EvidenceBundle(items=list(evidence.items)[:max_items])
    outcome.evidence = trimmed
    outcome.mids = tuple(mids[:top_n])
    outcome.empty = len(trimmed) == 0
    outcome.partial = produced == 0
    return outcome


def _second_hop(
    deps: object,
    spec: ChainSpec,
    root: str,
    mid: str,
    per_mid: int,
    deadline_at: float,
) -> tuple[list[str], list[Evidence] | None]:
    """返回 (裸词条列表, 子图原始证据)；二者只会有其一。"""
    if spec.hop2_facet:
        # 链 3：科室没有 QueryType，只能走子图端口（面的取值域由 FACETS 封闭）
        items = deps.kg_subgraph.query_subgraph(
            entities=[HealthEntity(mid, EntityType.DISEASE)],
            facets=(spec.hop2_facet,),
            hops=1,
            limit=per_mid,
            deadline_at=deadline_at,
        )
        return _values(items, per_mid), list(items)

    if spec.hop2_type is None:
        return [], None
    items = deps.kg.query(
        Intent(spec.hop2_type, HealthEntity(mid, spec.mid_type)), limit=per_mid
    )
    names = _values(items, per_mid)
    # 根实体不能再出现在第二跳（"感冒的药还能治感冒"）
    names = [n for n in names if _norm(n) != _norm(root)]
    return names, None


def _values(items: list[Evidence], limit: int) -> list[str]:
    out: list[str] = []
    for item in items:
        value = _norm(item.content)
        if value and value not in out:
            out.append(value)
        if len(out) >= limit:
            break
    return out


def _rebase(item: Evidence, *, root: str, mid: str, key: str) -> Evidence:
    """改写子图证据的归属：entity 必须是根实体，anchor 是事实归属节点。

    ``Evidence`` 是 frozen dataclass，``replace`` 会重跑 ``__post_init__`` 归一化；
    且**不得原地改 metadata**——模板适配器整批复用同一个 dict。
    """
    metadata = dict(item.metadata or {})
    metadata.update({"entity": root, "anchor": mid, "chain": key, "hop": 2})
    return Evidence(
        content=item.content,
        source_type=item.source_type,
        source_name=item.source_name,
        locator=item.locator,
        score=min(float(item.score or 0.0), 0.85),
        metadata=metadata,
    )


def _expired(deadline_at: float) -> bool:
    import time

    return deadline_at > 0 and time.monotonic() >= deadline_at

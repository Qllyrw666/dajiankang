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

import threading
import time
import unicodedata
from collections.abc import Mapping

from config.logging_config import get_logger

from contexts.medical_qa.domain.aliases import ENTITY_SYNONYMS
from contexts.medical_qa.domain.enums import EntityType
from contexts.medical_qa.domain.value_objects import HealthEntity, Question

from .errors import InfrastructureError
from .neo4j_client import Neo4jReadOnlyClient

logger = get_logger(__name__)

__all__ = [
    "GraphEntityResolver",
    "LABEL_ENTITY_TYPES",
    "ALL_NAMES_CYPHERS",
    "SYMPTOM_SYNONYMS",
]

# 值：(实体类型, 同长度时的优先级，越小越优先)。
# Department 是 v6 新增（反向问法「心内科看哪些病」需要科室作主体），优先级最低；
# Producer 仍不解析：251 条 drugs_of 两端同名，厂商数据不可用。
LABEL_ENTITY_TYPES: dict[str, tuple[EntityType, int]] = {
    "Disease": (EntityType.DISEASE, 0),
    "Symptom": (EntityType.SYMPTOM, 1),
    "Drug": (EntityType.DRUG, 2),
    "Food": (EntityType.FOOD, 3),
    "Check": (EntityType.EXAM, 4),
    "Department": (EntityType.DEPARTMENT, 5),
}

# 白名单常量 Cypher：标签是模块级常量，不接受用户输入；无参数、只读。
ALL_NAMES_CYPHERS: dict[str, str] = {
    label: f"MATCH (n:{label}) RETURN DISTINCT n.name AS name LIMIT 30000"
    for label in LABEL_ENTITY_TYPES
}

# 症状口语说法 → 图谱内实际 Symptom 名称（**代码侧查询扩展**，不改图谱数据、不改问题文本）。
# 仅收录语义确定、且目标名称在库内真实存在的极少量同义词；命中后实体的 aliases 保留
# 用户说法，供 ``evidence_targets_subject`` 判断「文献说咽痛、用户说嗓子疼」属同一主体。
# 未收录任何疾病 / 药品 / 食品词，避免扩大实体识别范围造成误命中。
SYMPTOM_SYNONYMS: dict[str, tuple[str, ...]] = {
    "嗓子疼": ("咽痛", "喉咙痛"),
    "嗓子痛": ("咽痛", "喉咙痛"),
    "嗓子发炎": ("咽痛",),
    "喉咙疼": ("喉咙痛", "咽痛"),
    "咽喉疼": ("咽痛", "喉咙痛"),
    "咽喉痛": ("咽痛", "喉咙痛"),
    "咽部疼痛": ("咽痛",),
    "咽部疼": ("咽痛",),
    # 2026-12-05 映射审查（只读图谱核对过疾病面）：
    # - 两眼干涩：11 病，top3 交感型颈椎病/产后目病/小儿疳眼，无急危重症；
    # - 鼻出血：110 病（"反复鼻出血"只有 2 病、top 是脑出血，作为共同结论更危险，故不选）。
    # - "眼干""流鼻血""心慌""发烧"本身就是图谱 Symptom 名，**不写映射**（否则同一问句
    #   会产出两个同义实体，把单症状问题变成多症状问题）。
    "眼睛发涩": ("两眼干涩",),
    "眼睛干涩": ("两眼干涩",),
    "眼涩": ("两眼干涩",),
    "鼻子流血": ("鼻出血",),
    "鼻子出血": ("鼻出血",),
}

#: 症状口语里的填充词：真实问句是「鼻子**还会**流血」「最近老是头疼」，
#: 直接 ``surface in text`` 匹配不到。匹配前先把这些词从问句副本里抹掉。
_FILLER_WORDS: tuple[str, ...] = (
    "还会",
    "总是",
    "老是",
    "经常",
    "一直",
    "最近",
    "有时候",
    "有时",
    "偶尔",
    "突然",
    "而且",
    "并且",
    "还有",
)


def _strip_fillers(text: str) -> str:
    """去掉症状表述里的填充词，只为同义词匹配服务（不改问题、不改图谱名）。"""
    compact = text
    for word in sorted(_FILLER_WORDS, key=len, reverse=True):
        compact = compact.replace(word, "")
    return compact

_MIN_NAME_LENGTH = 2
_DEFAULT_MAX_HITS = 5
# 名称表读取失败后的冷却：图谱短暂不可用时不要每个问题都重打一次库；
# 冷却结束再试，图谱恢复后实体识别自动回到可用（不会永久退化成空表）。
_DEFAULT_FAILURE_COOLDOWN_SECONDS = 30.0


def _nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").strip()


class GraphEntityResolver:
    """图谱实体解析器；构造不触发连接，首次 ``resolve`` 才读名称表。"""

    def __init__(
        self,
        client: Neo4jReadOnlyClient | None = None,
        *,
        max_hits: int = _DEFAULT_MAX_HITS,
        failure_cooldown_seconds: float = _DEFAULT_FAILURE_COOLDOWN_SECONDS,
    ) -> None:
        self._client = client or Neo4jReadOnlyClient()
        self._max_hits = max(1, int(max_hits))
        self._names_cache: dict[str, tuple[str, ...]] | None = None
        # 并发首调（asyncio.to_thread 多线程问答）会同时触发名称表加载：
        # 无锁时每个线程都跑一遍 5 条全量 Cypher，白白放大图谱压力。
        self._lock = threading.Lock()
        self._failure_cooldown = max(0.0, float(failure_cooldown_seconds))
        self._retry_at = 0.0

    @property
    def client(self) -> Neo4jReadOnlyClient:
        """底层只读客户端（可能由组合根与图谱适配器共享）；本类**不负责关闭**。"""
        return self._client

    def _all_names(self) -> dict[str, tuple[str, ...]]:
        """首次读回 5 类名称并缓存；失败返回空表并在冷却期内不重试。"""
        cached = self._names_cache
        if cached is not None:
            return cached
        if self._failure_cooldown and time.monotonic() < self._retry_at:
            return {label: () for label in ALL_NAMES_CYPHERS}
        with self._lock:
            # 双检锁：并发首调只跑一遍全量名称查询
            if self._names_cache is not None:
                return self._names_cache
            if self._failure_cooldown and time.monotonic() < self._retry_at:
                return {label: () for label in ALL_NAMES_CYPHERS}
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
                # 不固化失败结果：冷却结束后自动重试，图谱恢复即恢复增强能力
                logger.warning("图谱实体名称读取失败，本次不做实体识别增强")
                self._retry_at = time.monotonic() + self._failure_cooldown
                return {label: () for label in ALL_NAMES_CYPHERS}
            self._names_cache = result
            self._retry_at = 0.0
            return result

    def resolve(self, question: Question | str) -> tuple[HealthEntity, ...]:
        """返回按「匹配名称长度降序 → 标签优先级」排列的实体候选。"""
        text = question.normalized if isinstance(question, Question) else _nfkc(str(question or ""))
        if not text:
            return ()

        names = self._all_names()
        # 命中项：(名称长度, 标签优先级, 图谱原名, 实体类型, 别名, 出现位置 span)
        hits: list[tuple[int, int, str, EntityType, tuple[str, ...], tuple[int, int]]] = []
        for label, (entity_type, priority) in LABEL_ENTITY_TYPES.items():
            for graph_name in names.get(label, ()):
                normalized = _nfkc(graph_name)
                if len(normalized) >= _MIN_NAME_LENGTH and normalized in text:
                    index = text.find(normalized)
                    hits.append(
                        (
                            len(normalized), priority, graph_name, entity_type, (),
                            (index, index + len(normalized)),
                        )
                    )

        # 症状同义词扩展（只读代码侧映射）：把「嗓子疼」这类库外口语说法映射到库内真实
        # Symptom 名称。目标名称必须确实存在于名称表，否则不产出实体（不凭空造名字）。
        symptom_names = {_nfkc(n): n for n in names.get("Symptom", ())}
        symptom_priority = LABEL_ENTITY_TYPES["Symptom"][1]
        # surface 本身已是任一标签的图谱名（眼干/流鼻血/心慌/发烧）：直命中已足够，
        # 再映射会产出第二个同义实体，把单症状问题变成多症状问题（评审 §4.1）。
        known_surfaces = {
            _nfkc(name) for label_names in names.values() for name in label_names
        }
        # 真实问句带填充词（「鼻子**还会**流血」），在去填充词的副本上兜底匹配
        compact = _strip_fillers(text)
        for surface, canonicals in SYMPTOM_SYNONYMS.items():
            if _nfkc(surface) in known_surfaces:
                continue
            index = text.find(surface)
            if index < 0:
                index = compact.find(surface)
            if index < 0:
                continue
            for canonical in canonicals:
                graph_name = symptom_names.get(_nfkc(canonical))
                if graph_name is None:
                    continue
                hits.append(
                    (
                        len(surface), symptom_priority, graph_name, EntityType.SYMPTOM,
                        (surface,), (index, index + len(surface)),
                    )
                )

        # 同一 canonical 可能被「图谱名直命中」与「口语映射」同时产出（如文献/图谱含
        # 「鼻出血」而用户说「鼻子流血」）：合并为一条并累积 aliases，避免重复实体。
        merged: dict[tuple[str, EntityType], list] = {}
        merged_order: list[tuple[str, EntityType]] = []
        for item in hits:
            key = (item[2], item[3])
            slot = merged.get(key)
            if slot is None:
                merged[key] = list(item)
                merged_order.append(key)
                continue
            if item[4]:
                slot[4] = tuple(dict.fromkeys((*slot[4], *item[4])))
            if item[5][0] < slot[5][0]:
                slot[5] = item[5]
        hits = [
            (slot[0], slot[1], slot[2], slot[3], slot[4], slot[5])
            for slot in (merged[key] for key in merged_order)
        ]

        hits.sort(key=lambda item: (-item[0], item[1]))
        out: list[HealthEntity] = []
        seen: set[tuple[str, EntityType]] = set()
        # 科室名做「嵌套抑制」：命中「心内科」后，其中的「内科」不再单独算一个科室，
        # 否则「心内科看哪些病」会同时解析出心内科与内科两个主体。
        dept_spans: list[tuple[int, int]] = []
        for _, _, graph_name, entity_type, aliases, span in hits:
            key = (graph_name, entity_type)
            if key in seen:
                continue
            if entity_type is EntityType.DEPARTMENT:
                start, end = span
                if any(start >= held_start and end <= held_end for held_start, held_end in dept_spans):
                    continue
                dept_spans.append(span)
            seen.add(key)
            out.append(HealthEntity(graph_name, entity_type, aliases=aliases))
            if len(out) >= self._max_hits:
                break

        # 别名扩展（v5）：口语说法 → 图谱真实名称，**只追加在既有结果之后**。
        # 不能把别名命中塞进上面的 hits 再排序：别名普遍更短或更长，会改变
        # 前 5 个的顺序，进而翻转 services.py 里"首个实体类型"的判定。
        if len(out) < self._max_hits:
            index_by_type: dict[EntityType, dict[str, str]] = {}
            for label, (entity_type, _priority) in LABEL_ENTITY_TYPES.items():
                index_by_type.setdefault(entity_type, {})
                for graph_name in names.get(label, ()):
                    index_by_type[entity_type].setdefault(_nfkc(graph_name), graph_name)
            for surface, (targets, entity_type) in ENTITY_SYNONYMS.items():
                if surface not in text:
                    continue
                index = index_by_type.get(entity_type, {})
                for target in targets:
                    graph_name = index.get(_nfkc(target))
                    if graph_name is None:
                        continue
                    key = (graph_name, entity_type)
                    if key in seen:
                        break
                    seen.add(key)
                    out.append(HealthEntity(graph_name, entity_type, aliases=(surface,)))
                    break
                if len(out) >= self._max_hits:
                    break
        return tuple(out)

    def known_names(self, label: str) -> tuple[str, ...]:
        """某标签下的实体全名；标签不在白名单或名称表不可用时返回空 tuple。

        供证据守卫按「面向的目标标签」取白名单（见 ``application/guards.py``）。
        只读缓存，不额外打库。
        """
        if label not in ALL_NAMES_CYPHERS:
            return ()
        try:
            return self._all_names().get(label, ())
        except Exception as exc:  # noqa: BLE001 - 守卫是增强能力，失败按"无白名单"处理
            logger.warning("实体名称表读取失败，本次跳过名称守卫: %s", type(exc).__name__)
            return ()

    def clear_cache(self) -> None:
        """供测试或图谱名称变更后显式失效（不自动 TTL，同时清掉失败冷却）。"""
        with self._lock:
            self._names_cache = None
            self._retry_at = 0.0

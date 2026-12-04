"""P0 多轮会话记忆：应用层协议 + 规则改写（纯 Python，零 IO、零基础设施依赖）。

分层（对应 docs/多轮会话记忆方案.md v3 §4）：
- 本模块只依赖 ``domain``（值对象 / 枚举）与标准库，**不 import 任何 infrastructure**；
- ``ConversationMemoryPort`` 是应用层内部契约（仿 ``state.EntityHintsPort`` 先例），
  因此 ``domain`` 已冻结的端口签名保持不变；
- 适配器（SQLite / 将来的 Redis）由组合根注入 ``QADependencies.memory``。

铁律（v3 §3）：历史只用于**理解问题**，绝不进入 ``EvidenceBundle``；
``evidence_targets_subject`` / 可靠性检查的语义因此完全不变。

改写规则（v3 §7，逐条对应编号）：
- R1 省略标记 = ``ELLIPSIS_MARKERS``，**不含** ``怎么/为什么/如何``（疑问词会污染独立问题）；
- R2 指代判定用**前缀**匹配（``这|那|该|此|上述|前者|后者|它|他|她``），不枚举「这个病/这种病」；
- R3 裸省略句 ``那X呢`` 按「指代 / 信息面 / 已知实体 / 库外名词」四分类；
- R4 指代 + 额外内容走代词替换并去掉句首「那/那么」，**不得**被裸句分支吞掉；
- R4b 已知新实体（与工作记忆主体不同）→ 不改写，交给 ``inherit`` 节点做意图继承；
- R6 改写失败（空 / 等值 / ``Question.of`` 校验失败）一律回退原问题。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from contexts.medical_qa.domain.enums import EntityType, QueryType
from contexts.medical_qa.domain.value_objects import HealthEntity, Question

__all__ = [
    "ConversationTurn",
    "ConversationContext",
    "ConversationMemoryPort",
    "RewriteOutcome",
    "RuleBasedRewriter",
    "is_anaphora",
    "ANAPHORA_PREFIXES",
    "ELLIPSIS_MARKERS",
    "FACET_PHRASES",
    "FACET_WORDS",
]


# --- v3 §7.1：指代前缀（R2）---
ANAPHORA_PREFIXES: tuple[str, ...] = (
    "上述", "前者", "后者", "这个", "这种", "那个", "该", "此", "这", "那", "它", "他", "她",
)

# --- v3 §7.1：省略标记（R1；不含 怎么 / 为什么 / 如何）---
#
# 只有出现在**句首**才算省略（"那……/还有……"）。"呢" 不进这里：
# "感冒怎么治呢" 这类完整问句结尾的"呢"不是省略，补主体会污染独立问题；
# "X呢" 的裸省略形态由 ``_BARE_ELLIPSIS`` 单独处理。
ELLIPSIS_MARKERS: tuple[str, ...] = (
    "那么", "那", "还有", "继续", "再问", "换成", "改为",
)

#: 判断裸省略句里的 X 是不是「一整句问句」而不是名词短语（v3.1 修订）。
#: 例：「高血压是什么病呢」「高血压吃什么好呢」都不能当新主体，否则会误触意图继承。
_CLAUSE_WORDS: tuple[str, ...] = (
    "什么", "怎么", "如何", "为什么", "哪", "是否", "能不能", "可以", "需要",
    "应该", "吗", "是", "有", "会", "要", "吃", "喝", "治", "查", "好", "用",
)


def _looks_like_clause(text: str) -> bool:
    return any(word in text for word in _CLAUSE_WORDS)

# 信息面词 → 可被 domain 规则识别的规范问法。
#
# 为什么不是「主体 + 原词」：R3 要求「由 x 自身决定意图」，而 ``饮食`` 本身不是 domain
# 关键词（关键词是「饮食建议 / 吃什么」），直接拼接会退化成疾病—描述。因此这里只做
# 「同一信息面的规范化措辞」，不新增任何意图规则、不改 domain。
FACET_PHRASES: dict[str, str] = {
    "饮食": "饮食建议",
    "食物": "适合吃什么",
    "忌口": "忌口",
    "症状": "有哪些症状",
    "表现": "临床表现",
    "治疗": "怎么治疗",
    "怎么治": "怎么治疗",
    "原因": "病因",
    "病因": "病因",
    "检查": "做什么检查",
    "并发症": "并发症",
    "科室": "科室",
    "药物": "吃什么药",
    "用药": "吃什么药",
    "预防": "怎么预防",
    "护理": "护理",
    "预后": "预后",
    "费用": "费用",
}

#: 信息面词集合（``FACET_PHRASES`` 的键；单测与文档共用这一处定义）
FACET_WORDS: tuple[str, ...] = tuple(FACET_PHRASES)

#: 裸省略句（R3）：x 排除连接词与标点，保证「那它和睡眠呢」不落入本分支（R4）
_BARE_ELLIPSIS = re.compile(
    r"^(?:那|那么)?\s*(?P<x>[^\s，。！？?、和与跟及]{2,10})\s*(?:呢|怎么样|如何|好吗)[？?]?$"
)

#: 代词（R4）：``他/她/它`` 前面是「其」时不算指代（其他 / 其它）
_PRONOUN = re.compile(r"(?<!其)[他她它]")
_PRONOUN_WORDS: tuple[str, ...] = (
    "这个病", "这种病", "该病", "此病", "这个疾病", "这种疾病",
    "上述", "前者", "后者", "这个", "那个",
)

_LEADING_DEIXIS = ("那么", "那")


def _nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").strip()


def is_anaphora(text: str) -> bool:
    """R2：以指代前缀开头即视为指代（前缀匹配，不枚举具体名词）。"""
    probe = _nfkc(text)
    return any(probe.startswith(prefix) for prefix in ANAPHORA_PREFIXES)


def _contains_pronoun(text: str) -> bool:
    return bool(_PRONOUN.search(text)) or any(word in text for word in _PRONOUN_WORDS)


def _strip_leading_deixis(text: str) -> str:
    """去掉句首的「那 / 那么」（R4：替换后不留指代外壳）。"""
    probe = text.lstrip()
    for word in _LEADING_DEIXIS:
        if probe.startswith(word):
            return probe[len(word):].lstrip(" ，,")
    return probe


def _strip_marker_prefix(text: str) -> str:
    """剥掉「换成 / 改为」等标记前缀，便于判断核心词是不是实体（R3）。"""
    probe = text
    for word in ("换成", "改为", "再问", "还有"):
        if probe.startswith(word):
            return probe[len(word):].strip(" 　,，")
    return probe


@dataclass(frozen=True)
class ConversationTurn:
    """一轮已完成的问答（短期记忆单元）。``answer`` 存 ``Answer.text``，不含免责声明。"""

    question: str
    standalone_question: str = ""
    answer: str = ""
    status: str = ""
    intent: dict = field(default_factory=dict)
    entities: tuple[HealthEntity, ...] = ()
    created_at: float = 0.0


@dataclass(frozen=True)
class ConversationContext:
    """``recall`` 的读取结果：最近 N 轮（旧→新）+ 工作记忆槽位。"""

    turns: tuple[ConversationTurn, ...] = ()
    subject: HealthEntity | None = None
    last_intent: dict | None = None

    @property
    def is_empty(self) -> bool:
        return not self.turns and self.subject is None and self.last_intent is None


@runtime_checkable
class ConversationMemoryPort(Protocol):
    """会话记忆端口；**故障应返回空上下文 / 静默跳过，不向上抛**（v3 §12）。"""

    def load(self, session_id: str, limit: int = 3) -> ConversationContext:
        ...

    def append_turn(self, session_id: str, turn: ConversationTurn) -> None:
        ...

    def update_working(
        self,
        session_id: str,
        subject: HealthEntity | None,
        last_intent: dict | None,
    ) -> None:
        ...

    def clear(self, session_id: str) -> None:
        ...

    def ping(self) -> bool:
        ...


@dataclass(frozen=True)
class RewriteOutcome:
    """一次改写的结论；``question`` 始终是可直接交给下游的合法问题。"""

    question: Question
    standalone: str
    applied: bool = False
    method: str = "none"  # rule | none
    new_subject: bool = False
    bare_new_subject: bool = False


class RuleBasedRewriter:
    """规则改写器（P0 默认，零 LLM 成本）；任何异常均由调用方回退原问题（R6）。"""

    def rewrite(
        self,
        raw_question: str,
        context: ConversationContext,
        raw_hints: tuple[HealthEntity, ...] = (),
        *,
        max_length: int = 200,
    ) -> RewriteOutcome:
        original = Question.of(raw_question, max_length=max_length)
        subject = context.subject
        if subject is None or not subject.is_identified or not subject.name:
            return RewriteOutcome(question=original, standalone=original.normalized)
        if not context.turns:
            # 首轮：没有可承接的历史，绝不改写（v3 §7.1 规则 0）
            return RewriteOutcome(question=original, standalone=original.normalized)

        text = original.normalized

        # --- R3：裸省略句「那X呢 / X怎么样」 ---
        bare = _BARE_ELLIPSIS.match(text)
        if bare:
            x = _nfkc(bare.group("x"))
            core = _strip_marker_prefix(x)
            if is_anaphora(x) or is_anaphora(core):
                return self._apply(original, subject.name, max_length, bare_new=False)
            facet = FACET_PHRASES.get(core)
            if facet is not None:
                # 信息面词：补主体 + 规范问法；**不**触发意图继承（由问法自身决定意图）
                return self._apply(
                    original, f"{subject.name} {facet}", max_length, bare_new=False
                )
            if x in ELLIPSIS_MARKERS or core in ELLIPSIS_MARKERS:
                # 「还有呢 / 继续呢」：x 本身只是标记词，补主体即可
                return self._apply(original, subject.name, max_length, bare_new=False)
            if _looks_like_clause(x):
                # v3.1：「高血压是什么病呢」这类**完整问句**不是裸省略。
                # 原样保留，不能标成新主体（否则会误触 inherit，答成上一轮的药品）。
                # v3.2 例外：X 恰好是图谱实体名时按实体处理（见下），
                # 否则「那有机磷中毒呢」会因名字里带「有」被判成整句，继承静默失效。
                primary = next((h for h in raw_hints if h.is_identified and h.name), None)
                if not (
                    primary is not None and primary.name != subject.name and x == primary.name
                ):
                    return RewriteOutcome(question=original, standalone=text)
            # 已知实体或库外名词：都不改写。已识别实体交给 inherit 继承上一轮固定意图；
            # 库外名词（如「新冠」）没有 hints，inherit 自然不会触发（v3 §8 条件 3）。
            return RewriteOutcome(
                question=original,
                standalone=text,
                new_subject=True,
                bare_new_subject=True,
            )

        # --- R4：指代 + 额外内容（必须走替换，不能只剩主体名）---
        if _contains_pronoun(text):
            replaced = self._replace_pronoun(text, subject.name)
            replaced = _strip_leading_deixis(replaced)
            if replaced and replaced != text:
                return self._apply(original, replaced, max_length, bare_new=False)

        # --- R4b：已知新实体（与工作记忆主体不同）→ 不改写 ---
        primary = next((h for h in raw_hints if h.is_identified and h.name), None)
        if primary is not None and primary.name != subject.name:
            # v3.2：「换成X / 改为X」是显式的省略式换主体，语义等同于「X + 上一轮问法」，
            # 因此允许意图继承；其余「实体已出现」的自足问句（如「糖尿病和高血压哪个危险」）
            # 仍不继承，避免把独立问题硬套上一轮的药品/症状模板。
            switch_verb = text.startswith("换成") or text.startswith("改为")
            return RewriteOutcome(
                question=original,
                standalone=text,
                new_subject=True,
                bare_new_subject=switch_verb,
            )

        # --- R1/规则 5：省略标记只在**句首**生效；主体已在句中则不重复补 ---
        #
        # v3.1：原实现用 `marker in text`，会把「那高血压患者能吃海鲜吗」拼成
        # 「高血压 那高血压患者能吃海鲜吗」（主体重复）。两条约束：
        #   1) 只认句首标记（那/那么/还有/继续/再问/换成/改为）；
        #   2) `subject.name in text` 时视为自足问句，不改写。
        for marker in ELLIPSIS_MARKERS:
            if not text.startswith(marker):
                continue
            if subject.name in text:
                break
            core_text = (
                _strip_leading_deixis(text) if marker in ("那", "那么") else text
            )
            return self._apply(
                original, f"{subject.name} {core_text}", max_length, bare_new=False
            )

        return RewriteOutcome(question=original, standalone=text)

    # ---------------- 内部 ----------------

    @staticmethod
    def _replace_pronoun(text: str, subject_name: str) -> str:
        """按「长词优先」替换代词，避免「这个病」被「这个」抢先切碎。"""
        out = text
        for word in _PRONOUN_WORDS:
            out = out.replace(word, subject_name)
        out = _PRONOUN.sub(subject_name, out)
        return _nfkc(out)

    @staticmethod
    def _apply(
        original: Question,
        candidate: str,
        max_length: int,
        *,
        bare_new: bool,
    ) -> RewriteOutcome:
        """R6：候选为空 / 与原文相同 / 校验失败（超长、空白）一律回退原问题。"""
        text = _nfkc(candidate)
        if not text or not text.strip():
            return RewriteOutcome(question=original, standalone=original.normalized)
        if text == original.normalized:
            return RewriteOutcome(question=original, standalone=original.normalized)
        try:
            question = Question.of(text, max_length=max_length)
        except (ValueError, TypeError):
            return RewriteOutcome(question=original, standalone=original.normalized)
        return RewriteOutcome(
            question=question,
            standalone=question.normalized,
            applied=True,
            method="rule",
            bare_new_subject=bare_new,
        )


def last_intent_payload(intent, subject: HealthEntity | None) -> dict:
    """工作记忆 ``last_intent`` 的落库结构（v3 §8 继承所需字段）。"""
    payload: dict = {
        "query_type": intent.query_type.value,
        "food_relation": intent.food_relation.value,
        "confidence": float(intent.confidence),
    }
    if subject is not None and subject.is_identified:
        payload["subject"] = {"name": subject.name, "type": subject.type.value}
    return payload


def intent_from_payload(payload: dict | None) -> tuple[QueryType, dict] | None:
    """把落库的 ``last_intent`` 还原成 (QueryType, payload)；非法内容返回 None。"""
    if not isinstance(payload, dict):
        return None
    try:
        query_type = QueryType(str(payload.get("query_type") or ""))
    except ValueError:
        return None
    if not query_type.is_fixed:
        return None
    return query_type, payload


def entity_from_payload(payload: object) -> HealthEntity | None:
    """工作记忆里的 ``subject`` 结构 → ``HealthEntity``；损坏时返回 None。"""
    if not isinstance(payload, dict):
        return None
    name = str(payload.get("name") or "").strip()
    if not name:
        return None
    try:
        entity_type = EntityType(str(payload.get("type") or EntityType.UNKNOWN.value))
    except ValueError:
        entity_type = EntityType.UNKNOWN
    return HealthEntity(name, entity_type)

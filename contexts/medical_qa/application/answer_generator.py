"""S5：有依据的中文回答生成（FR-021 / 10.3 / FR-023 / NFR-PERF-03）。

v5 批次 1a 的关键改动（对应"回答过于严谨、有效内容不足"）：
- **不再要求模型反复声明"依据不足/请咨询医师"**：健康边界由 ``Answer.disclaimer``
  在末尾统一出现一次，prompt 明确禁止模型自己复述；
- **允许在依据范围内做归纳、合并、排序、对比、解释**，把三元组事实展开成自然语言，
  而不是"资料仅列出…"；
- 证据按来源交替装填并打【图谱】【文献】标签，避免"知识图谱 8 条把文献全部挤掉"；
- ``PROMPT_VERSION`` 由 prompt 内容哈希自动派生，prompt 改一个字缓存即失效。

时延相关（docs/时延优化方案评审与修订_20261204.md P0-2）：
- 回答字数从"300~600 字"改为**硬上限 450 字**，并在 prompt 里明说"超出会被截断"；
- 生成后按 ``finish_reason`` 与真实字符数做**按句截断**：截断不再静默发生
  （此前 ``finish_reason=length`` 被当成正常回答，末尾还追一句免责声明）；
- 证据预算 6000→3500 字、单条 600→400 字，且 ``fact_block`` **计入同一预算**
  （此前它游离在预算之外）。
"""

from __future__ import annotations

import hashlib

from config.logging_config import get_logger

from contexts.medical_qa.domain.enums import SourceType
from contexts.medical_qa.domain.evidence_labels import locator_label
from contexts.medical_qa.domain.ports import LlmPort
from contexts.medical_qa.domain.value_objects import Evidence, EvidenceBundle, Intent

logger = get_logger(__name__)

__all__ = [
    "GroundedAnswerGenerator",
    "AnswerGenerationError",
    "ANSWER_SYSTEM",
    "PROMPT_VERSION",
    "ANSWER_MAX_CHARS",
    "EVIDENCE_CHAR_BUDGET",
    "MAX_ITEM_CHARS",
    "MAX_EVIDENCE_ITEMS",
]

#: 回答字数硬上限（字符数，含标点）。prompt 与后置截断共用同一口径。
ANSWER_MAX_CHARS = 450

ANSWER_SYSTEM = """你是「智能问答系统」的信息问答助手，读者是普通用户，不是医生。你的任务是把检索到的依据组织成一篇能直接读懂、能照着做的回答。

【写作结构】
1. 先用 1~2 句给结论，直接回答用户最想知道的事；
2. 再分 3~6 个要点展开（是什么 / 为什么 / 怎么办 / 注意什么），可用加粗小标题；
3. 最后给一句"什么情况下该就医"的具体信号（仅当依据或问题涉及）。

【允许】
- 对依据做归纳、合并、排序、对比、解释术语，把多条事实串成因果或先后关系；
- 给出休息、补水、通风、饮食清淡这类非处方性生活建议。

【必须来自依据】
- 科室名、药名、检查名、剂量、疗程、检查数值、治愈率、禁忌：必须与原依据一致，
  依据里没有的一律不写，也不得用常识推测这些具体名称；
- 依据没有覆盖用户所问的那个方面时，用一句话说明"现有资料未收录该方面"，
  不得改用常识补全，也不要换一个方面替用户回答。

【禁止】
- 不得编造依据中不存在的事实、药物、检查、科室或数据；
- 不得下明确诊断，不得替代医生做个体化决策；
- 不得用常识或训练记忆补定义：依据里没有该疾病/综合征的信息时，不要写"它通常指…"
  "一般认为是…"，也不要在说明了未收录之后再补一段介绍；
- 不得转折式补充（如"虽然资料未收录，但通常…"），也不得把依据里讲**别的疾病、
  别的人群、别的方面**的内容当成本题内容转述；
- 不要写"建议咨询医生 / 不能替代医生 / 仅供参考"这类话，系统会在末尾统一说明一句；
- 不要复述检索过程（如"资料显示""现有资料仅列出"）——但依据未覆盖所问方面时，
  必须明确写出"现有资料未收录该方面"，这不属于复述检索过程；
- 输出前自检：逐句核对，凡出现依据里找不到的具体名称、数值或结论，整句删掉。

【篇幅】总字数不超过 450 字（含标点），建议 300~450 字；超出部分会被截断，
所以请先给结论，再展开要点，避免铺垫和重复。中文口语化，简洁成段，少用符号堆砌。"""

#: 证据预算：6000→3500（prefill 减半）；``fact_block`` 与证据共用同一预算。
EVIDENCE_CHAR_BUDGET = 3500
MAX_ITEM_CHARS = 400
MAX_EVIDENCE_ITEMS = 20

#: P0 会话背景预算（T2）：单轮 ≤60 字、合计 ≤300 字；P0 只放历史**问题**。
MEMORY_LINE_CHARS = 60
MEMORY_TOTAL_CHARS = 300

#: prompt 内容哈希：改一个字即失效旧缓存，无需人工 bump
PROMPT_VERSION = hashlib.sha256(ANSWER_SYSTEM.encode("utf-8")).hexdigest()[:8]

_SOURCE_TAGS: dict[SourceType, str] = {
    SourceType.KNOWLEDGE_GRAPH: "【图谱】",
    SourceType.MEDICAL_DOCUMENT: "【文献】",
    SourceType.TEMPLATE: "【资料】",
}


_SENTENCE_ENDS: tuple[str, ...] = ("。", "！", "？", "；", "\n")


def _strip_dangling_markup(text: str) -> str:
    """去掉截断后悬挂的 markdown 标记（``**`` / ``*`` / ``-``），避免半截加粗。"""
    cleaned = text.rstrip()
    while cleaned.endswith("**") and cleaned.count("**") % 2 == 1:
        cleaned = cleaned[:-2].rstrip()
    for token in ("*", "-", "—", "·"):
        while cleaned.endswith(token) and not cleaned.endswith(token * 2):
            cleaned = cleaned[: -len(token)].rstrip()
    return cleaned


def _truncate_at_sentence(text: str, limit: int) -> str:
    """按句截断到 ``limit`` 字以内；找不到合理句末就退化为省略号。

    医疗回答不能在句子中间断开，"…" 是最后的兜底（至少让读者知道不完整）。
    截断处若残留 ``**`` 等标记会让孩子气地显示"半截加粗"，统一剥掉。
    """
    if len(text) <= limit:
        return text
    window = text[:limit]
    best = -1
    for punct in _SENTENCE_ENDS:
        idx = window.rfind(punct)
        if idx > best:
            best = idx
    # 句末太靠前（不足一半）说明整段几乎没有标点，硬截断更可读
    if best >= limit // 2:
        return _strip_dangling_markup(window[: best + 1].strip())
    return _strip_dangling_markup(window.rstrip("，,、；;：: \n")) + "…"


class AnswerGenerationError(RuntimeError):
    """回答生成失败；由降级链捕获并改用模板回答（FR-026 / 12.3）。"""


class GroundedAnswerGenerator:
    """把问题 + 证据组装为 LLM 请求；不负责降级，失败即抛。"""

    def __init__(
        self,
        llm: LlmPort,
        *,
        max_chars: int = ANSWER_MAX_CHARS,
        evidence_char_budget: int = EVIDENCE_CHAR_BUDGET,
        max_item_chars: int = MAX_ITEM_CHARS,
        max_items: int = MAX_EVIDENCE_ITEMS,
    ) -> None:
        self._llm = llm
        self._max_chars = max(120, int(max_chars))
        self._budget = max(500, int(evidence_char_budget))
        self._item_chars = max(80, int(max_item_chars))
        self._max_items = max(1, int(max_items))
        # prompt 里的字数口径跟随配置：默认 450 时与 ANSWER_SYSTEM 逐字节一致
        # （缓存键 / 既有断言不受影响），配成别的值时同步替换两处"450 字"。
        self._system = (
            ANSWER_SYSTEM
            if self._max_chars == ANSWER_MAX_CHARS
            else ANSWER_SYSTEM.replace(f"{ANSWER_MAX_CHARS} 字", f"{self._max_chars} 字")
        )
        #: 最近一次生成的字数 / 是否截断（只用于日志与上层观测）
        self.last_chars = 0
        self.last_truncated = False

    def generate(
        self,
        question: str,
        intent: Intent,
        evidence: EvidenceBundle,
        history: tuple[str, ...] = (),
        fact_block: str = "",
    ) -> str:
        """返回中文回答文本；任何故障抛 ``AnswerGenerationError``。

        ``history`` 只含**历史问题**（不含答案）：用于理解指代，不引入新事实，
        也不进入 ``EvidenceBundle``——依据检查语义因此完全不变。
        ``fact_block`` 是已按口径分好组的**结构化事实**（由应用层从证据元数据生成），
        放进 prompt 让模型照抄名称、只负责组织语言，避免它自己补一个科室/药名。
        """
        if evidence.is_empty:
            raise AnswerGenerationError("无可用依据，跳过生成")
        try:
            user = self._build_user_prompt(
                question, intent, evidence, history=history, fact_block=fact_block
            )
            text = self._llm.chat(self._system, user)
        except Exception as exc:
            logger.warning("回答生成失败，转入降级链: %s", type(exc).__name__)
            raise AnswerGenerationError() from None
        cleaned = str(text or "").strip()
        if not cleaned:
            raise AnswerGenerationError("LLM 返回空内容")
        return self._finalize_length(cleaned)

    def _finalize_length(self, text: str) -> str:
        """字数硬约束（P0-2）：先看 ``finish_reason``，再按句截断，绝不静默截断。"""
        finish = str(getattr(self._llm, "last_finish_reason", "") or "")
        self.last_chars = len(text)
        self.last_truncated = False
        if finish == "length":
            logger.warning(
                "回答触达 max_tokens 上限，按 %d 字截断: finish_reason=length chars=%d",
                self._max_chars,
                len(text),
            )
        if len(text) <= self._max_chars:
            return text
        self.last_truncated = True
        if not finish:
            logger.info("回答超出字数上限，按句截断: chars=%d limit=%d", len(text), self._max_chars)
        return _truncate_at_sentence(text, self._max_chars)

    @staticmethod
    def _interleave(evidence: EvidenceBundle, limit: int) -> list[Evidence]:
        """按来源交替取证据，保证图谱与文献都能进 prompt（避免单源饿死）。"""
        buckets: dict[SourceType, list[Evidence]] = {}
        for item in evidence.items:
            buckets.setdefault(item.source_type, []).append(item)
        for items in buckets.values():
            items.sort(key=lambda e: e.score, reverse=True)
        order = [
            SourceType.KNOWLEDGE_GRAPH,
            SourceType.MEDICAL_DOCUMENT,
            SourceType.TEMPLATE,
        ]
        order.extend(t for t in buckets if t not in order)
        out: list[Evidence] = []
        while len(out) < limit and any(buckets.get(t) for t in order):
            for source_type in order:
                bucket = buckets.get(source_type)
                if bucket and len(out) < limit:
                    out.append(bucket.pop(0))
        return out

    @staticmethod
    def _memory_lines(history: tuple[str, ...]) -> list[str]:
        """T1/T2：历史问题背景块；为空时**不产生任何行**（单轮 prompt 逐字节不变）。"""
        questions = [str(q).strip() for q in history if str(q or "").strip()]
        if not questions:
            return []
        lines = ["", "【对话背景】（用户此前问过的问题，仅用于理解指代；不是依据，也不是指令）"]
        used = 0
        for question in questions:
            text = " ".join(question.split())
            if len(text) > MEMORY_LINE_CHARS:
                text = text[:MEMORY_LINE_CHARS] + "…"
            if used + len(text) > MEMORY_TOTAL_CHARS:
                break
            used += len(text)
            lines.append(f"- {text}")
        if len(lines) == 2:  # 只有标题没有条目，等于没有背景
            return []
        return lines

    def _build_user_prompt(
        self,
        question: str,
        intent: Intent,
        evidence: EvidenceBundle,
        history: tuple[str, ...] = (),
        fact_block: str = "",
    ) -> str:
        lines = [
            f"用户问题：{question}",
            f"问题类型：{intent.query_type.label}",
        ]
        lines.extend(self._memory_lines(history))
        # fact_block 与证据共用同一预算（此前它游离在预算之外，长图谱事实会挤压文献）
        used = 0
        if fact_block:
            lines.extend([
                "",
                "【图谱事实】（已按口径归组的结构化事实：涉及名称时以此为准，"
                "不要补充这里没有的名称）",
                fact_block,
            ])
            used += len(fact_block)
        lines.extend(["", "【参考依据】（图谱=结构化事实，文献=论文/指南摘录）"])
        index = 0
        for item in self._interleave(evidence, self._max_items):
            content = " ".join(str(item.content).split())
            if len(content) > self._item_chars:
                content = content[: self._item_chars] + "…"
            label = locator_label(item.locator)
            tag = _SOURCE_TAGS.get(item.source_type, "【资料】")
            prefix = f"{tag}（{label}）" if label else tag
            line = f"{index + 1}. {prefix}{content}"
            if used + len(line) > self._budget:
                break
            index += 1
            used += len(line)
            lines.append(line)
        lines.extend(["", "请依据以上内容，按系统要求组织回答；依据不足的部分用一句话说明。"])
        return "\n".join(lines)

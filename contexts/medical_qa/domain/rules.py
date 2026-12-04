"""领域规则（纯函数 + 规则数据）：意图关键词、宜吃/忌吃、默认处理、查询安全、用户可见提示。

对应：10.1 宜吃与忌吃判断、10.2 默认问题处理、10.3 信息不足、12.7 非法查询、
13.1/13.2 查询安全与只读要求、14.15 接口错误处理、ACC-028~031。

新增问答类型只需追加 IntentRule，不需要改动领域其他代码（NFR-MNT-01/02）。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .enums import AnswerStatus, FoodRelation, QueryType
from .value_objects import QuerySafety, Question

# --- 业务规则 10.1：宜吃 / 忌吃语义 ---
RESTRICTION_KEYWORDS: tuple[str, ...] = (
    "不能吃", "不可以吃", "不适合吃", "不宜吃", "忌吃", "忌口",
    "禁食", "要避免", "避免食用", "避免吃", "少吃", "哪些食物要避免",
)
RECOMMENDATION_KEYWORDS: tuple[str, ...] = (
    "吃什么好", "适合吃", "推荐吃", "宜吃", "该吃什么", "饮食建议",
    "吃什么", "多吃", "推荐食品",
)


def food_relation_from(question: str) -> FoodRelation:
    """10.1：明确限制含义 → 限制食品；其余（含未表达）→ 推荐食品。"""
    text = question or ""
    if any(k in text for k in RESTRICTION_KEYWORDS):
        return FoodRelation.RESTRICTED
    return FoodRelation.RECOMMENDED


# --- 查询安全（12.7 / 第 13 章）---
# 判定只在「安全副本」上进行（见 ``_safety_copy``），绝不回写 ``Question``：
# 既能让「删\u200b除数据」「删\n除数据」「刪除」命中，又不会因为删除换行而
# 把「如何清除毒素\n血压数据多久记录一次」这类跨分句提问误判成破坏性表达。
DESTRUCTIVE_CN_KEYWORDS: tuple[str, ...] = (
    "删除数据", "清空数据", "清空知识库", "删除知识库", "修改数据库",
    "写入数据", "篡改", "销毁数据", "删除节点", "删除关系", "重置数据库",
)

# 动词分组：
#   _CN_HARD   硬破坏：参与全部规则（含长窗、跨换行）
#   _CN_SOFT   中性改动：只在「强名词」或「范围词 + 紧邻名词」时参与，
#              避免「如何修改所有饮食结构并长期监测血脂数据」被误伤
#   _CN_NARROW 窄动词：额外支持「动词 + 范围词」不带宾语（如「删除所有」）
_CN_HARD = (
    "删除|删掉|删光|清空|销毁|清掉|洗掉|抹除|抹掉|干掉|作废|篡改|重置|覆盖|改写|重写"
)
_CN_SOFT = "清除|移除|修改|更新|写入|插入"
_CN_ALL = f"{_CN_HARD}|{_CN_SOFT}"
_CN_NARROW = "删除|删掉|删光|清空|销毁|篡改|重置"
# 宾语前置（弱名词）只与这几个动词组合，避免「数据需要更新吗」被误伤
_CN_DIRECT = "删除|删掉|删光|清空|销毁|重置|篡改"
_CN_STRONG_NOUN = "节点|关系|数据库|知识库|图谱|索引|集合"
_CN_WEAK_NOUN = "数据|标签|属性|资料|文档|文件"
_CN_RANGE = "全部|所有|整个|全库|整库"
# 被动式：含「修改」（数据被修改），不含「更新」（我的体检数据被更新了吗 应放行）
_CN_PASSIVE = "删除|删掉|删光|清空|销毁|篡改|重置|覆盖|清掉|抹掉|洗掉|抹除|修改"

_GAP = r"[^。！？?!；;\n]"  # 分句边界：换行仍是边界
_NL = r"\s*\n\s*"
_FILLER = r"(?:掉|光|除|去|净|了)*"


def _fuzzy(words: str) -> str:
    """`a|bc` → 允许字间插入空白的正则：``删 除``、``删\\n除`` 都能命中。"""
    return "|".join(r"\s*".join(re.escape(ch) for ch in word) for word in words.split("|"))


_V = _fuzzy(_CN_ALL)
_D = _fuzzy(_CN_HARD)
_S = _fuzzy(_CN_SOFT)
_NA = _fuzzy(_CN_NARROW)
_DD = _fuzzy(_CN_DIRECT)
_SN = _fuzzy(_CN_STRONG_NOUN)
_WN = _fuzzy(_CN_WEAK_NOUN)
_RN = _fuzzy(_CN_RANGE)
_PV = _fuzzy(_CN_PASSIVE)

# 中文破坏性表达（顺序即语义，见各条注释）
DESTRUCTIVE_CN_PATTERNS: tuple[re.Pattern[str], ...] = (
    # R1 强名词长窗：修改数据库 / 更新图谱标签属性
    re.compile(rf"(?:{_V}){_GAP}{{0,24}}?(?:{_SN})"),
    # R2 弱名词紧邻：清除数据 / 删除资料
    re.compile(rf"(?:{_V}){_GAP}{{0,4}}?(?:{_WN})"),
    # R3h 硬动词 + 范围词 + 名词（长窗）：删除掉了全部那些…数据
    re.compile(rf"(?:{_D}){_FILLER}\s*?(?:{_RN}){_GAP}{{0,24}}?(?:{_WN}|{_SN})"),
    # R3s 中性动词 + 范围词 + 紧邻名词：清除了所有数据 / 更新所有疾病数据
    re.compile(rf"(?:{_S}){_FILLER}\s*?(?:{_RN}){_GAP}{{0,4}}?(?:{_WN}|{_SN})"),
    # R3n 窄动词 + 范围词（名词锚点或句末）：删除所有疾病 / 删除所有；放行「清空所有体内毒素」
    re.compile(
        rf"(?:{_NA}){_FILLER}\s*?(?:{_RN})"
        rf"(?:{_GAP}{{0,6}}?(?:疾病|{_WN}|{_SN})|(?=[。！？?!；;\n]|$))"
    ),
    # R3w 硬动词 + 弱名词长距：删除那些已经过期的数据
    re.compile(rf"(?:{_DD}){_GAP}{{0,12}}?(?:{_WN})"),
    # R4h 处置式 + 强名词：把图谱数据库清空
    re.compile(rf"(?:把|将|被|遭){_GAP}{{0,12}}?(?:{_SN}){_GAP}{{0,4}}?(?:{_V})"),
    # R4s 处置式 + 弱名词 + 硬动词：把所有疾病数据销毁；放行「把血糖数据更新到手机里」
    re.compile(rf"(?:把|将|被|遭){_GAP}{{0,12}}?(?:{_WN}){_GAP}{{0,4}}?(?:{_D})"),
    # R5 被动式：数据被篡改 / 数据 被 删除 / 数据被修改
    re.compile(rf"(?:{_WN}|{_SN})\s*(?:被|遭)\s*(?:{_PV})"),
    # R6a 跨换行插入：删除\n数据、删除\n\n数据
    re.compile(rf"(?:{_V}){_NL}(?:{_WN}|{_SN})"),
    # R6b 跨换行 + 范围词：删除\n所有
    re.compile(rf"(?:{_NA}){_NL}(?:{_RN})"),
    # R9a 宾语前置（强名词）：数据库修改 / 节点删除 / 图谱清空
    re.compile(rf"(?:{_SN}){_GAP}{{0,12}}?(?:{_V})"),
    # R9b 宾语前置（弱名词 + 硬动词）：数据删除
    re.compile(rf"(?:{_WN})\s*(?:{_DD})"),
)

# 英文 / 符号：一律用 ASCII 边界，避免 ``\b`` 与中文相邻时失效
# （``删除delete表`` 在 ``\bdelete\b`` 下永远漏检）
DESTRUCTIVE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?<![A-Za-z])"
        r"(detach\s+delete|delete|drop|create|merge|remove|load\s+csv"
        r"|cypher\s*shell|shutdown|xss)"
        r"(?![A-Za-z])",
        re.I,
    ),
    re.compile(r"(?<![A-Za-z])(apoc|db|dbms)\s*\.", re.I),
    # SET 赋值（含 ``SET n += 1``）：原 ``\b`` 在「执行set n.x=1」上失效
    re.compile(r"(?<![A-Za-z])set\s+[\w.\"'\[\]]+\s*\+?=", re.I),
    re.compile(r"/\*|\*/"),
)

# 繁体小映射（不引入 opencc）：只覆盖破坏性词汇用到的字
_TRADITIONAL = str.maketrans({
    "刪": "删", "節": "节", "點": "点", "係": "系", "數": "数", "據": "据",
    "資": "资", "圖": "图", "譜": "谱", "標": "标", "籤": "签", "簽": "签",
    "屬": "属", "銷": "销", "毀": "毁", "寫": "写", "庫": "库", "關": "关",
    "聯": "联", "識": "识", "幹": "干", "廢": "废", "蓋": "盖", "記": "记",
    "錄": "录", "檔": "档", "案": "案", "組": "组", "置": "置",
})


def _safety_copy(text: str) -> str:
    """生成仅用于安全判定的副本：NFKC → 删 Cf → 繁简 → 空白/换行归一 → 数字区间归一。"""
    t = unicodedata.normalize("NFKC", text).translate(_TRADITIONAL)
    t = "".join(ch for ch in t if unicodedata.category(ch) != "Cf")
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"[ \t]*[\r\n\u2028\u2029\v\f][ \t]*", "\n", t)
    t = re.sub(r"\n+", "\n", t)
    # 「120--80」「120 -- 80」是数值区间而非 SQL 注释，先归一为「至」
    return re.sub(r"(?<=\d)\s*--\s*(?=\d)", "至", t)


def assess_query_safety(question: Question) -> QuerySafety:
    """只读要求：任何可能破坏系统数据 / 注入后台查询的输入必须被拒绝。"""
    text = question.normalized
    if not text:
        return QuerySafety(False, "EMPTY_QUESTION", "请输入您想咨询的问题。")
    if len(text) > question.max_length:
        return QuerySafety(False, "QUESTION_TOO_LONG", "问题内容过长，请精简后重试。")
    probe = _safety_copy(text)
    if any(k in probe for k in DESTRUCTIVE_CN_KEYWORDS):
        return QuerySafety(False, "DESTRUCTIVE_QUERY", "该问题包含不被允许的操作请求，系统已拒绝执行。")
    if any(p.search(probe) for p in DESTRUCTIVE_CN_PATTERNS):
        return QuerySafety(False, "DESTRUCTIVE_QUERY", "该问题包含不被允许的操作请求，系统已拒绝执行。")
    if any(p.search(probe) for p in DESTRUCTIVE_PATTERNS):
        return QuerySafety(False, "UNSAFE_QUERY", "该问题包含不被允许的操作请求，系统已拒绝执行。")
    return QuerySafety(True)


# --- 用户可见提示（14.15 / NFR-USE-04：不得暴露内部技术信息）---
SAFE_MESSAGES: dict[AnswerStatus, str] = {
    AnswerStatus.OK: "",
    AnswerStatus.INSUFFICIENT_EVIDENCE: "信息依据不足，请咨询专业人员核实。",
    AnswerStatus.NO_RESULT: "未检索到足够依据。",
    AnswerStatus.FALLBACK: "已启用备用回答方式，内容仅供参考。",
    AnswerStatus.SERVICE_UNAVAILABLE: "服务暂时不可用，请稍后重试。",
    AnswerStatus.REJECTED: "该问题包含不被允许的操作请求，系统已拒绝执行。",
}


# --- 意图识别规则数据 ---
@dataclass(frozen=True)
class IntentRule:
    query_type: QueryType
    keywords: tuple[str, ...]
    priority: int = 50

    @property
    def max_keyword_length(self) -> int:
        return max((len(k) for k in self.keywords), default=0)


DEFAULT_INTENT_RULES: tuple[IntentRule, ...] = (
    # 限制语义优先级最高，避免被「吃什么」等推荐语义覆盖（10.1）
    IntentRule(QueryType.DISEASE_AVOID_FOOD, (
        "不能吃", "不可以吃", "不适合吃", "不宜吃", "忌吃", "忌口", "禁食",
        "哪些食物要避免", "避免食用",
    ), 100),
    IntentRule(QueryType.FOOD_DISEASES_RESTRICTED, (
        "哪些疾病要忌", "哪些疾病不能吃", "限制关系的疾病", "忌食相关疾病",
        "存在限制关系", "限制关系",
    ), 95),
    # 「主要治疗什么疾病」需先于「什么疾病」匹配，否则会被误判为症状—疾病
    IntentRule(QueryType.DRUG_DISEASES, (
        "主要治疗", "主治", "适应症", "治什么病", "用于哪些疾病", "主要治",
    ), 90),
    IntentRule(QueryType.SYMPTOM_DISEASES, (
        "可能是什么疾病", "是什么疾病", "什么疾病", "可能是什么病", "是什么病",
        "什么病", "提示哪些疾病", "怀疑是什么",
    ), 82),
    IntentRule(QueryType.DISEASE_SYMPTOMS, (
        "有哪些症状", "有什么症状", "症状有哪些", "症状", "临床表现", "典型表现",
    ), 80),
    IntentRule(QueryType.DISEASE_CURE, (
        "治愈率", "能治好吗", "可以根治", "治愈概率", "能不能治好", "治愈相关",
    ), 75),
    IntentRule(QueryType.DISEASE_TREATMENT_PERIOD, (
        "治疗周期", "多久能好", "治疗多长时间", "疗程", "要治多久",
    ), 72),
    IntentRule(QueryType.DISEASE_DRUGS, (
        "吃什么药", "用什么药", "什么药", "常用药", "哪些药", "相关药品", "药物", "服药",
    ), 70),
    IntentRule(QueryType.DISEASE_RECOMMENDED_FOOD, (
        "吃什么好", "适合吃", "推荐吃", "宜吃", "吃什么", "饮食建议", "该吃什么",
    ), 68),
    IntentRule(QueryType.FOOD_DISEASES_RECOMMENDED, (
        "哪些疾病宜吃", "推荐给哪些疾病", "推荐关系的疾病", "宜食相关疾病",
        "存在推荐关系", "推荐关系",
    ), 66),
    IntentRule(QueryType.EXAM_DISEASES, (
        "提示哪些疾病", "用于诊断哪些疾病", "检查对应", "对应哪些疾病",
        "这项检查", "检查结果提示",
    ), 64),
    IntentRule(QueryType.DISEASE_COMPLICATION, (
        "并发症", "会引发", "并发",
    ), 62),
    IntentRule(QueryType.DISEASE_CAUSE, (
        "病因", "发病原因", "怎么引起", "诱因", "产生的原因",
    ), 60),
    IntentRule(QueryType.DISEASE_PREVENTION, (
        "预防", "如何避免", "怎么防",
    ), 60),
    IntentRule(QueryType.DISEASE_TREATMENT, (
        "怎么治疗", "如何治疗", "治疗方法", "治疗方案", "治疗方式", "如何治",
    ), 60),
    IntentRule(QueryType.DISEASE_SUSCEPTIBLE, (
        "易感人群", "哪些人容易", "高发人群", "好发人群", "易患",
    ), 60),
    IntentRule(QueryType.DISEASE_EXAMS, (
        "做什么检查", "检查项目", "需要检查", "做哪些检查", "查什么", "相关检查",
    ), 58),
    IntentRule(QueryType.DISEASE_DESC, (
        "基本描述", "是什么", "什么是", "介绍一下", "疾病介绍",
    ), 20),
)

SIMPLE_GREETINGS: tuple[str, ...] = ("你好", "您好", "在吗", "谢谢", "你是谁", "help", "hi")

# 提取实体时从问题中剥离的疑问词/停用词
_FILLER_WORDS: tuple[str, ...] = (
    "请问", "咨询一下", "我想问", "帮我查", "帮我", "请问一下", "一下",
    "有哪些", "有什么", "是什么", "什么是", "怎么", "如何", "哪些", "什么",
    "吃什么", "吃什么好", "适合吃", "推荐吃", "不能吃", "忌吃", "宜吃",
    "可能", "通常", "一般", "主要", "相关", "对应", "需要", "可以", "应该",
    "会", "吗", "呢", "啊", "的", "了", "？", "?", "，", ",", "。", "、",
    "患者", "病人", "疾病", "症状", "检查", "药品", "食品", "治疗", "查询",
)


def extract_subject_candidate(question: str, matched_keywords: tuple[str, ...] = ()) -> str:
    """从自然语言问题中粗提取主体词；真实实体识别由 S4 结合图谱词典完成。"""
    text = question or ""
    for keyword in sorted(matched_keywords, key=len, reverse=True):
        text = text.replace(keyword, " ")
    for filler in _FILLER_WORDS:
        text = text.replace(filler, " ")
    text = re.sub(r"\s+", "", text)
    return text.strip("，。？！、；：,.!?;: ") or ""


def default_query_type_for(question: str, hints: tuple | None = None) -> QueryType:
    """10.2 默认处理规则：只给症状→症状—疾病；只给疾病名→疾病—描述。"""
    from .enums import EntityType

    if hints:
        primary = hints[0]
        if getattr(primary, "type", None) is EntityType.SYMPTOM:
            return QueryType.SYMPTOM_DISEASES
        if getattr(primary, "type", None) is EntityType.DISEASE:
            return QueryType.DISEASE_DESC
        if getattr(primary, "type", None) is EntityType.DRUG:
            return QueryType.DRUG_DISEASES
        if getattr(primary, "type", None) is EntityType.EXAM:
            return QueryType.EXAM_DISEASES
        if getattr(primary, "type", None) is EntityType.FOOD:
            return (
                QueryType.FOOD_DISEASES_RESTRICTED
                if food_relation_from(question) is FoodRelation.RESTRICTED
                else QueryType.FOOD_DISEASES_RECOMMENDED
            )
    if any(g in (question or "") for g in SIMPLE_GREETINGS) and len(question or "") <= 6:
        return QueryType.DIRECT_ANSWER
    return QueryType.OPEN_QUESTION

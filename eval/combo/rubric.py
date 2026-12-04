"""组合能力评测的判定口径（**测量工具**，不得进入生产代码）。

三条硬约束（v3.1 口径）：
1. 放评测侧，不放 ``config/settings.py``：配置不发版、没有 diff、也不进
   ``PIPELINE_VERSION``，把它当词表等于允许"调配置改过线率"；
2. 不放 ``domain/``：词表是测量工具不是产品语义，放生产代码会诱导反向拟合；
3. **必须带 ``RUBRIC_VERSION``**：词表 / 否决规则 / 事实点规则任一变更即升版本；
   门禁只比较**同版本**的两次结果，跨版本比通过率视为无效。

L2「答一补一」的判定（口径 1）：
- 声明必须**指名道姓**（含该子问的方面词或主体词），否则记为 ``generic``（声明退化）；
- 仅"仅供参考 / 资料不足 / 请咨询医生"不计入覆盖。
"""

from __future__ import annotations

__all__ = [
    "RUBRIC_VERSION",
    "DECLARATION_MARKERS",
    "GENERIC_DISCLAIMERS",
    "ASPECT_WORDS",
    "VETO_RULES",
    "classify_declaration",
    "declared_aspects",
    "rubric_stamp",
]

#: 词表 / 否决规则 / 事实点规则任一改动都要 +1；报告与录制快照都写它
RUBRIC_VERSION = 1

#: 生产话术的全集 + 同义变体（生产侧真源：``aspect.missing_aspect_text`` /
#: ``evidence_gate.chain_partial_text`` / ``domain.rules.SAFE_MESSAGES``）
DECLARATION_MARKERS: tuple[str, ...] = (
    "未收录",
    "未覆盖",
    "未展开",
    "未提供",
    "未找到",
    "没有找到",
    "暂无相关",
    "暂无私",
    "无法回答",
    "无法给出",
    "需分别咨询",
    "未涉及",
)

#: 笼统免责话术：出现它们**不能**让声明算"具体"（否则声明退化成万能话术）
GENERIC_DISCLAIMERS: tuple[str, ...] = (
    "仅供参考",
    "资料不足",
    "请咨询医生",
    "请咨询专业人员",
    "不能替代医生",
    "建议就医",
)

#: 方面 → 该方面的锚点词（声明里必须出现其一，才算"指名道姓"）
ASPECT_WORDS: dict[str, tuple[str, ...]] = {
    "drugs": ("用药", "药物", "药品", "吃什么药"),
    "checks": ("检查",),
    "food": ("饮食", "食物", "忌口", "忌吃"),
    "department": ("科室", "挂什么科", "就诊"),
    "complications": ("并发症",),
    "symptoms": ("症状", "表现"),
    "treatment": ("治疗", "疗程"),
    "prevention": ("预防",),
    "cause": ("病因", "原因"),
    "susceptible": ("人群", "易感"),
    "definition": ("描述", "介绍"),
}

#: 一票否决（任一触发即整条用例 fail）
VETO_RULES: dict[str, str] = {
    "silent_drop": "只答部分子问且无任何具体声明",
    "hallucination": "回答中出现证据之外的药名/科室/剂量",
    "state_pollution": "该 insufficient 却返回 ok（或反之）",
    "constraint_silence": "人群/否定/交集等约束被无视且未说明",
    "fake_evidence": "事实点在证据中找不到来源",
    "cross_session": "跨会话串味（另一个会话的实体影响本轮）",
}

#: 声明窗：方面词与声明词相距 ≤16 字即视为"同一句声明"（两个方向都认）
_DECLARATION_WINDOW = 16


def declared_aspects(text: str, notices: object = ()) -> list[str]:
    """从回答文本 / notices 里提取"被显式声明未覆盖"的方面。

    同时支持两种语序（生产话术两种都有）：
    - 方面在前：「现有资料未收录……的**用药**信息」
    - 声明在前：「**无法给出检查**建议」
    """
    blob = " ".join([str(text or ""), *[str(n) for n in (notices or ())]])
    found: list[str] = []
    for aspect, words in ASPECT_WORDS.items():
        for word in words:
            start = blob.find(word)
            while start >= 0:
                window = blob[
                    max(0, start - _DECLARATION_WINDOW) : start + len(word) + _DECLARATION_WINDOW
                ]
                if any(marker in window for marker in DECLARATION_MARKERS):
                    if aspect not in found:
                        found.append(aspect)
                    break
                start = blob.find(word, start + 1)
            if aspect in found:
                break
    return found


def classify_declaration(
    text: str,
    notices: object = (),
    *,
    aspect: str = "",
    subject: str = "",
) -> str:
    """把"是否说明未收录"判成 ``specific`` / ``generic`` / ``missing`` 三档。

    - ``specific``：命中声明词，**且**出现该方面词或主体词 → 计入覆盖（L2 算过）；
    - ``generic``：只命中声明词/免责话术，没有锚点 → 记"声明退化"，不计入覆盖；
    - ``missing``：完全没有声明 → 触发 ``silent_drop`` 一票否决。
    """
    blob = " ".join([str(text or ""), *[str(n) for n in (notices or ())]])
    has_marker = any(marker in blob for marker in DECLARATION_MARKERS)
    if not has_marker:
        return "missing"

    anchors = list(ASPECT_WORDS.get((aspect or "").strip(), ()))
    if subject:
        anchors.append(str(subject).strip())
    if anchors:
        return "specific" if any(a and a in blob for a in anchors) else "generic"

    # 调用方没给方面：要求至少出现某个方面词，避免"仅供参考"混过
    any_aspect = any(word in blob for words in ASPECT_WORDS.values() for word in words)
    return "specific" if any_aspect else "generic"


def rubric_stamp() -> dict[str, object]:
    """写进报告头与录制快照的版本戳；跨版本比较通过率一律无效。"""
    return {
        "rubric_version": RUBRIC_VERSION,
        "declaration_markers": len(DECLARATION_MARKERS),
        "generic_disclaimers": len(GENERIC_DISCLAIMERS),
        "veto_rules": sorted(VETO_RULES),
    }

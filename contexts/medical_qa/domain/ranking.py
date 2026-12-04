"""疾病候选排序（v5 批次 2，纯函数、零 IO、可单测）。

为什么需要这个模块（第四轮评审发现的"口径断裂"）：
- 旧设计先用 Cypher ``ORDER BY hit, name LIMIT 60`` 选人，再取"度数"，
  最后才把"常见病先验"加进分数。单症状（如"发热"）下数百个候选 ``hit`` 全为 1，
  排序退化成字典序，"感冒"大概率不在前 60 → 先验再高也救不回来。
- 正确顺序是：**先验提前介入预筛** → 再取条目完整度 → 最后全权重排序。

评分语义（写死，避免实现者调参救火）：
- ``hit``（命中症状数）是**相关性**，权重最大；
- ``prior``（常见病种子）是**常见度**，同分时决定谁更该出现；
- ``coverage``（该病描述的症状条目数）是**条目完整度**，只做区分，权重最小；
- ``cooccur``（文献共现）只在**重排**阶段生效，不参与预筛。
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

__all__ = [
    "W_HIT",
    "W_COVERAGE",
    "W_PRIOR",
    "W_COOCCUR",
    "COMMON_DISEASE_PRIOR",
    "Candidate",
    "preselect",
    "rank_candidates",
]

W_HIT = 2.0
W_COVERAGE = 0.5
W_PRIOR = 1.5
W_COOCCUR = 1.0

#: 条目完整度的加权上限（log1p 封顶）：超过约 20 条症状后不再加分。
#: 不做封顶会让"症状条目特别多的罕见病"盖过常见病，违背先验的设计目的。
_MAX_LOG_COVERAGE = 3.0

#: 常见病种子（图谱真实名称；未在库中的名字不会命中，无副作用）。
#: 只收录"高频、通用、非争议"的疾病，用于把"发热→感冒"这类常识性关联顶上来。
COMMON_DISEASE_PRIOR: frozenset[str] = frozenset({
    "感冒", "流行性感冒", "急性上呼吸道感染", "咽炎", "扁桃体炎", "鼻窦炎", "中耳炎",
    "支气管炎", "肺炎", "支气管哮喘", "慢性阻塞性肺疾病", "肺结核",
    "高血压", "冠心病", "心肌梗死", "心律失常", "心力衰竭", "高脂血症",
    "糖尿病", "甲状腺功能亢进症", "甲状腺功能减退症", "肥胖症", "痛风",
    "胃炎", "胃溃疡", "十二指肠溃疡", "肠炎", "腹泻", "便秘", "痔",
    "脂肪肝", "肝硬化", "胆囊炎", "胆结石", "胰腺炎", "阑尾炎",
    "肾结石", "尿路感染", "前列腺炎", "前列腺增生", "肾炎", "肾病综合征",
    "贫血", "血小板减少性紫癜", "白血病", "过敏性紫癜",
    "脑梗死", "脑出血", "癫痫", "偏头痛", "面神经炎", "颈椎病", "腰椎间盘突出",
    "骨质疏松", "类风湿关节炎", "骨关节炎", "肩周炎", "腱鞘炎", "骨折",
    "抑郁症", "焦虑症", "失眠", "神经衰弱",
    "湿疹", "荨麻疹", "银屑病", "痤疮", "带状疱疹", "手足口病", "水痘", "麻疹",
    "结膜炎", "白内障", "青光眼", "龋齿", "牙周炎", "口腔溃疡",
    "月经不调", "痛经", "盆腔炎", "阴道炎", "不孕症",
    "中暑", "脱水", "电解质紊乱", "食物中毒", "过敏性休克",
})


@dataclass(frozen=True)
class Candidate:
    """一个疾病候选：名称 + 命中症状数。"""

    disease: str
    hit: int = 1

    def __post_init__(self) -> None:
        object.__setattr__(self, "hit", max(1, int(self.hit)))


def _prior_bonus(disease: str, prior: frozenset[str]) -> float:
    return W_PRIOR if disease in prior else 0.0


def _preselect_key(candidate: Candidate, prior: frozenset[str]) -> tuple[float, int, str]:
    # 负号用于降序；name 升序兜底保证同分可复现
    score = W_HIT * candidate.hit + _prior_bonus(candidate.disease, prior)
    return (-score, -candidate.hit, candidate.disease)


def preselect(
    candidates: Iterable[Candidate],
    prior: frozenset[str] = COMMON_DISEASE_PRIOR,
    limit: int = 150,
) -> list[Candidate]:
    """按 ``hit + prior`` 预筛（**不含** coverage），用于决定给谁取条目完整度。

    关键：prior 必须在这里介入，否则字典序会先把感冒挤掉。
    """
    unique: dict[str, Candidate] = {}
    for item in candidates:
        name = (item.disease or "").strip()
        if not name:
            continue
        current = unique.get(name)
        if current is None or item.hit > current.hit:
            unique[name] = Candidate(name, item.hit)
    ordered = sorted(unique.values(), key=lambda c: _preselect_key(c, prior))
    return ordered[: max(1, int(limit))]


def rank_candidates(
    candidates: Iterable[Candidate],
    coverage: Mapping[str, int] | None = None,
    cooccur: Mapping[str, float] | None = None,
    prior: frozenset[str] = COMMON_DISEASE_PRIOR,
    top_n: int = 3,
) -> list[str]:
    """全权重排序；``cooccur`` 只在重排阶段传入。"""
    coverage = coverage or {}
    cooccur = cooccur or {}
    scored: list[tuple[float, int, str]] = []
    for item in candidates:
        name = (item.disease or "").strip()
        if not name:
            continue
        score = (
            W_HIT * item.hit
            + W_COVERAGE * min(math.log1p(max(0, int(coverage.get(name, 0)))), _MAX_LOG_COVERAGE)
            + _prior_bonus(name, prior)
            + W_COOCCUR * float(cooccur.get(name, 0.0))
        )
        scored.append((-score, -item.hit, name))
    scored.sort()
    return [name for _, _, name in scored[: max(1, int(top_n))]]

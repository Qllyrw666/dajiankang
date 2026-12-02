"""F3：证据 locator → 中文语义标签（纯领域常量，零 IO、零外部依赖）。

图谱证据的 ``content`` 只有裸词条（如「腐竹」），关系语义只在 ``locator``
（``no_eat`` / ``has_symptom`` …）。不把语义显式传给生成模型时，模型只能说
「资料列出了腐竹，但未说明是否可以吃」，产出自相矛盾的答复。

本模块只做映射：已知 locator 给出短中文标签，未知 locator 返回空串（不猜）。
"""

from __future__ import annotations

__all__ = ["RELATION_LABELS", "locator_label"]

# 键与 infrastructure/cypher_templates.py 中的 locator 保持一致（属性名或关系名）
RELATION_LABELS: dict[str, str] = {
    # 关系类
    "has_symptom": "症状",
    "acompany_with": "并发症",
    "no_eat": "忌吃",
    "do_eat|recommand_eat": "宜吃",
    "command_drug|recommand_drug": "药品",
    "need_check": "检查",
    # 属性类
    "cause": "病因",
    "prevent": "预防",
    "cure_lasttime": "治疗周期",
    "cure_way": "治疗方式",
    "cure_prob": "治愈相关",
    "easy_get": "易感人群",
    "desc": "描述",
}


def locator_label(locator: str) -> str:
    """返回 locator 对应的中文语义标签；未知 locator 返回空串。"""
    return RELATION_LABELS.get((locator or "").strip(), "")

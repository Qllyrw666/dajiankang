"""调试 trace 的**白名单视图**（只读，不参与任何决策）。

为什么需要单独一层：
- ``internal_flags`` 直接暴露路由策略（``aspect:`` / ``chain:`` / ``inherited`` /
  ``doc_signal``），等于把"哪条规则赢了"告诉调用方，可被用来构造绕过问法；
  因此只放白名单键，且只在 dev/test + 双开关下外露。
- 评测需要它做机器判定：M3 裁决一致率、M7 记忆正确率（"该改写未改写"）、
  M10 裁决分，在 HTTP 层只能靠这几个键。

契约：键集合固定 5 个（``query_type`` / ``internal_flags`` / ``evidence_facets`` /
``new_subject`` / ``bare_new_subject``）。**改这个集合属于对外契约变更**，
``tests/unit/test_w1_combo_infra.py`` 有字面断言锁死。
"""

from __future__ import annotations

__all__ = ["TRACE_KEYS", "ALLOWED_FLAGS", "ALLOWED_FLAG_PREFIXES", "debug_view", "filter_trace"]

#: 对外可见的 trace 键（顺序即报告里的展示顺序）
TRACE_KEYS: tuple[str, ...] = (
    "query_type",
    "internal_flags",
    "evidence_facets",
    "new_subject",
    "bare_new_subject",
)

#: 完整匹配的内部标记
ALLOWED_FLAGS: frozenset[str] = frozenset({
    "inherited",
    "default_intent",
    "doc_signal",
    "open_signal",
    "llm_intent",
})

#: 前缀匹配的内部标记（面向 / 组合链）
ALLOWED_FLAG_PREFIXES: tuple[str, ...] = ("aspect:", "chain:")


def _visible_flag(flag: str) -> bool:
    text = str(flag)
    return text in ALLOWED_FLAGS or text.startswith(ALLOWED_FLAG_PREFIXES)


def filter_trace(debug: object) -> dict[str, object]:
    """边界处的第二道白名单：**不信任生产者**（替身 / 未来新增节点）。

    ``debug_view`` 保证真实服务只产白名单键；接口层再过滤一次，防止
    "某个替身或新节点多塞了一个键"直接把内部信息漏出去。
    """
    data = debug if isinstance(debug, dict) else {}
    return {key: data[key] for key in TRACE_KEYS if key in data}


def debug_view(state: object) -> dict[str, object]:
    """从最终状态生成白名单视图；未知字段一律丢弃（宁可少，不可多）。"""
    data = state if isinstance(state, dict) else {}
    intent = data.get("intent")
    query_type = getattr(getattr(intent, "query_type", None), "value", "")
    flags = [str(f) for f in (data.get("internal_flags") or []) if _visible_flag(str(f))]

    facets: list[str] = []
    evidence = data.get("evidence")
    for item in getattr(evidence, "items", ()) or ():
        facet = str((getattr(item, "metadata", None) or {}).get("facet") or "").strip()
        if facet and facet not in facets:
            facets.append(facet)

    return {
        "query_type": str(query_type or ""),
        "internal_flags": flags,
        "evidence_facets": sorted(facets),
        "new_subject": bool(data.get("new_subject")),
        "bare_new_subject": bool(data.get("bare_new_subject")),
    }

"""领域常量：口语别名组 → 图谱标准名（v5 批次 1a）。

背景（用户反馈的两条真实路径）：
- "发烧怎么办" / "发热怎么办"：图谱里症状节点可能叫 ``发烧``、也可能叫 ``发热``，
  旧实现只收录了 8 条嗓子类同义词，另一种说法实体会话为空 → 图谱查空；
- "发烧吃什么药"：即使识别出症状，``QueryType.DISEASE_DRUGS`` 期望的主体是
  ``Disease``，症状主体被丢弃 → 又退化成用口语词查 Disease → 必空。

实现方式：**等价组**。每组内的说法互为别名，解析时只取"名称表里真实存在"的那一个，
因此半角/全角、口语/书面语、库里叫"发烧"而用户说"发热"都能双向命中。
目标名不存在时静默丢弃（绝不凭空造实体）。

刻意不引入 YAML/数据文件：``entity_resolver`` 的既有裁决是"运行时不新增词典
数据文件"，这里保持纯代码常量，离线与单测零文件依赖。
"""

from __future__ import annotations

from .enums import EntityType

__all__ = ["SYNONYM_GROUPS", "ENTITY_SYNONYMS", "ALIAS_TARGETS"]

#: 等价组：(组内所有说法, 实体类型)
#: 组内任一说法的别名 = 其余说法；解析器只采纳名称表里真实存在的那个。
SYNONYM_GROUPS: tuple[tuple[tuple[str, ...], EntityType], ...] = (
    # --- 症状 ---
    (("发热", "发烧", "体温升高", "体温高", "身上发烫"), EntityType.SYMPTOM),
    (("高热", "高烧"), EntityType.SYMPTOM),
    (("低热", "低烧"), EntityType.SYMPTOM),
    (("呼吸困难", "喘不上气", "气短"), EntityType.SYMPTOM),
    (("腹泻", "拉肚子"), EntityType.SYMPTOM),
    (("恶心", "想吐"), EntityType.SYMPTOM),
    (("咽痛", "嗓子疼", "嗓子痛", "喉咙疼", "喉咙痛", "咽喉疼", "咽喉痛"), EntityType.SYMPTOM),
    (("头晕", "头晕目眩"), EntityType.SYMPTOM),
    # 体重类口语：图谱里只有「肥胖」（Symptom，度数 4），用户常说"有点胖/超重"。
    # 注意 surface 一律 ≥2 字——解析器对别名只做子串匹配、不做长度过滤。
    (("肥胖", "超重", "偏胖", "有点胖", "发福", "体重超标"), EntityType.SYMPTOM),
    # --- 疾病 ---
    (("感冒", "普通感冒", "伤风", "上感", "急性上呼吸道感染"), EntityType.DISEASE),
    (("高血压", "血压高", "血压偏高", "血压升高"), EntityType.DISEASE),
    (("糖尿病", "血糖高", "血糖偏高"), EntityType.DISEASE),
    (("脑卒中", "中风", "脑梗死", "脑出血"), EntityType.DISEASE),
    (("心肌梗死", "心梗"), EntityType.DISEASE),
    (("甲状腺功能亢进症", "甲亢"), EntityType.DISEASE),
    (("甲状腺功能减退症", "甲减"), EntityType.DISEASE),
    # --- 科室 ---
    # 口语里"看心脏内科/心血管内科"，图谱科室节点用的是简称；目标名不存在时静默丢弃。
    (("心内科", "心血管内科", "心脏内科"), EntityType.DEPARTMENT),
    (("呼吸内科", "呼吸科"), EntityType.DEPARTMENT),
    (("消化内科", "消化科"), EntityType.DEPARTMENT),
    (("儿科综合", "儿科"), EntityType.DEPARTMENT),
    (("耳鼻喉科", "五官科"), EntityType.DEPARTMENT),
    # --- 检查 ---
    (("血常规", "抽血"), EntityType.EXAM),
    (("X线检查", "X线", "拍片子"), EntityType.EXAM),
)

#: 口语说法 → (组内其余说法, 实体类型)。由等价组自动展开，避免手写不对称。
ENTITY_SYNONYMS: dict[str, tuple[tuple[str, ...], EntityType]] = {
    surface: (
        tuple(other for other in group if other != surface),
        entity_type,
    )
    for group, entity_type in SYNONYM_GROUPS
    for surface in group
}

#: 所有别名目标名（供检索层做"实体白名单"校验，禁止 LLM 自由生成实体）
ALIAS_TARGETS: frozenset[str] = frozenset(
    surface for group, _ in SYNONYM_GROUPS for surface in group
)

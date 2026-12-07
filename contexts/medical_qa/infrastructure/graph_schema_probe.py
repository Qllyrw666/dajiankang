"""知识图谱只读 schema 探查（S2-1）。

产物：
- ``docs/图谱Schema.md``：标签属性 / 2 条截断样例值 / 节点数；关系方向组合 / 计数 /
  关系属性 / 样例三元组。
- ``docs/图谱关系映射表.md``：10 种关系 → 需求第 9 章 18 类问答的**初步**映射建议。

约束：
- 全部查询只读、参数化（标签与关系名来自 db.labels()/db.relationshipTypes() 后经白名单校验）；
- 样例值统一截断到 60 字符，每个标签最多 2 条，不导出全量数据；
- 探查前后比对节点总数，不一致即视为异常。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from config.settings import get_settings

from .errors import InfrastructureError, UnsafeQueryError
from .neo4j_client import Neo4jReadOnlyClient

_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_SAMPLE_LIMIT = 2
_TRIPLE_SAMPLE_LIMIT = 3
_VALUE_PREVIEW_LEN = 60
_PROBE_TIMEOUT = 60.0

DOCS_DIR = Path(__file__).resolve().parents[1] / "docs"


def _safe_identifier(value: str) -> str:
    """标签 / 关系名只允许反引号包裹的字母数字标识符，杜绝拼接注入。"""
    if not _SAFE_IDENTIFIER.fullmatch(value or ""):
        raise UnsafeQueryError("图谱标识符不合法，系统已拒绝执行。")
    return value


def _preview(value: Any) -> str:
    """样例值预览：截断 + 类型标注，避免长文本进入文档。"""
    if value is None:
        return "—"
    if isinstance(value, (list, tuple)):
        text = ", ".join(str(v) for v in value[:5])
        if len(value) > 5:
            text += f" …(共{len(value)}项)"
    else:
        text = str(value)
    text = text.replace("|", "\\|").replace("\n", " ").replace("\r", " ")
    if len(text) > _VALUE_PREVIEW_LEN:
        text = text[:_VALUE_PREVIEW_LEN] + "…"
    return text or "—"


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    return type(value).__name__


def _label_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return "+".join(str(v) for v in value) or "(无标签)"
    return str(value or "(无标签)")


@dataclass
class LabelSchema:
    label: str
    node_count: int
    properties: dict[str, str] = field(default_factory=dict)
    samples: list[dict[str, str]] = field(default_factory=list)


@dataclass
class RelationSchema:
    name: str
    combos: list[tuple[str, str, int]] = field(default_factory=list)
    properties: tuple[str, ...] = ()
    samples: list[tuple[str, str, str, str]] = field(default_factory=list)


@dataclass
class GraphSchemaReport:
    total_nodes_before: int
    total_nodes_after: int
    labels: list[LabelSchema]
    relations: list[RelationSchema]

    @property
    def is_consistent(self) -> bool:
        return self.total_nodes_before == self.total_nodes_after


class GraphSchemaProbe:
    """只读探查器；不持有 driver 生命周期，由调用方负责 close。"""

    def __init__(self, client: Neo4jReadOnlyClient, *, timeout: float = _PROBE_TIMEOUT) -> None:
        self._client = client
        self._timeout = timeout

    def run(self) -> GraphSchemaReport:
        before = self._client.node_count()
        labels = [
            row["label"]
            for row in self._client.query(
                "CALL db.labels() YIELD label RETURN label ORDER BY label",
                timeout=self._timeout,
            )
        ]
        rel_names = [
            row["relationshipType"]
            for row in self._client.query(
                "CALL db.relationshipTypes() YIELD relationshipType "
                "RETURN relationshipType ORDER BY relationshipType",
                timeout=self._timeout,
            )
        ]
        label_schemas = [self._probe_label(name) for name in labels]
        relation_schemas = [self._probe_relation(name) for name in rel_names]
        after = self._client.node_count()
        report = GraphSchemaReport(before, after, label_schemas, relation_schemas)
        if not report.is_consistent:
            raise InfrastructureError("图谱探查前后节点数不一致，已中止。")
        return report

    def _probe_label(self, label: str) -> LabelSchema:
        tag = _safe_identifier(label)
        count = int(
            self._client.query(
                f"MATCH (n:`{tag}`) RETURN count(n) AS c", timeout=self._timeout
            )[0]["c"]
        )
        rows = self._client.query(
            f"MATCH (n:`{tag}`) RETURN n AS node LIMIT {_SAMPLE_LIMIT}",
            timeout=self._timeout,
        )
        properties: dict[str, str] = {}
        samples: list[dict[str, str]] = []
        for row in rows:
            node = row.get("node")
            if not isinstance(node, dict):
                continue
            for key, value in node.items():
                properties.setdefault(key, _type_name(value))
            samples.append({key: _preview(value) for key, value in node.items()})
        properties = dict(sorted(properties.items()))
        return LabelSchema(label, count, properties, samples)

    def _probe_relation(self, rel: str) -> RelationSchema:
        tag = _safe_identifier(rel)
        combos: list[tuple[str, str, int]] = []
        for row in self._client.query(
            f"MATCH (a)-[r:`{tag}`]->(b) "
            "RETURN labels(a) AS la, labels(b) AS lb, count(*) AS c "
            "ORDER BY c DESC LIMIT 20",
            timeout=self._timeout,
        ):
            combos.append((_label_text(row.get("la")), _label_text(row.get("lb")), int(row["c"])))

        prop_names: set[str] = set()
        for row in self._client.query(
            f"MATCH ()-[r:`{tag}`]->() RETURN keys(r) AS ks LIMIT 5",
            timeout=self._timeout,
        ):
            prop_names.update(str(k) for k in (row.get("ks") or []))

        samples: list[tuple[str, str, str, str]] = []
        for row in self._client.query(
            f"MATCH (a)-[r:`{tag}`]->(b) "
            "RETURN labels(a) AS la, a.name AS an, labels(b) AS lb, b.name AS bn "
            f"LIMIT {_TRIPLE_SAMPLE_LIMIT}",
            timeout=self._timeout,
        ):
            samples.append(
                (
                    _label_text(row.get("la")),
                    _preview(row.get("an")),
                    _label_text(row.get("lb")),
                    _preview(row.get("bn")),
                )
            )
        return RelationSchema(rel, combos, tuple(sorted(prop_names)), samples)


# --- 文档渲染 ---------------------------------------------------------------

def render_schema_markdown(report: GraphSchemaReport) -> str:
    lines: list[str] = [
        "# 智能问答系统知识图谱 — Schema 探查报告（S2-1）",
        "",
        "> 来源：Neo4j `ai0923` 库，**只读探查**；样例值已截断，每个标签最多 2 条。",
        "> 本报告用于 S4 编写 18 类 Cypher 模板，请确认后再定稿。",
        "",
        "## 1. 概览",
        "",
        "| 指标 | 值 |",
        "|---|---|",
        f"| 节点总数（探查前 / 后） | {report.total_nodes_before} / {report.total_nodes_after} |",
        f"| 节点标签数 | {len(report.labels)} |",
        f"| 关系类型数 | {len(report.relations)} |",
        f"| 零写入校验 | {'通过（前后一致）' if report.is_consistent else '**失败**'} |",
        "",
        "## 2. 节点标签、属性与样例值",
        "",
    ]
    for item in report.labels:
        lines.extend(
            [
                f"### `{item.label}` — {item.node_count} 个节点",
                "",
                "| 属性名 | 类型 |",
                "|---|---|",
            ]
        )
        if item.properties:
            lines.extend(f"| `{k}` | `{v}` |" for k, v in item.properties.items())
        else:
            lines.append("| （无属性） | — |")
        lines.extend(["", "样例值（截断预览）：", ""])
        if item.samples:
            for idx, sample in enumerate(item.samples, 1):
                pairs = "; ".join(f"{k}={v}" for k, v in sample.items())
                lines.append(f"- 样例 {idx}: {pairs or '（空）'}")
        else:
            lines.append("- （该标签无节点）")
        lines.append("")

    lines.extend(["## 3. 关系类型、方向与计数", ""])
    for item in report.relations:
        lines.extend(
            [
                f"### `{item.name}`",
                "",
                "方向组合（起点标签 → 终点标签，按数量降序，最多 20 组）：",
                "",
                "| 起点 | 终点 | 关系数 |",
                "|---|---|---|",
            ]
        )
        if item.combos:
            for start, end, count in item.combos:
                lines.append(f"| `{start}` | `{end}` | {count} |")
        else:
            lines.append("| （无关系实例） | — | 0 |")
        lines.extend(
            [
                "",
                f"关系属性：{'、'.join(f'`{p}`' for p in item.properties) if item.properties else '（无）'}",
                "",
                "样例三元组：",
                "",
            ]
        )
        if item.samples:
            for start_label, start_name, end_label, end_name in item.samples:
                lines.append(f"- `{start_label}`({start_name}) -[:`{item.name}`]-> `{end_label}`({end_name})")
        else:
            lines.append("- （无）")
        lines.append("")

    lines.extend(
        [
            "## 4. 结论与约束",
            "",
            "- 所有查询均通过 `Neo4jReadOnlyClient` 的 `AccessMode.READ` 只读会话执行，",
            "  并在发送前经过写语句黑名单校验；探查未对图谱做任何写入。",
            "- 关系名保留库中原始拼写（含 `acompany_with` / `recommand_*` / `command_drug`），",
            "  S4 按字面使用，不改名、不做拼写纠正。",
            "- 属性与方向以本报告为准；S4 需对 18 类问答逐类用样例问题验证后再定稿 Cypher。",
            "",
        ]
    )
    return "\n".join(lines)


# 关系 → 18 类问答的初步建议（S2 只出建议，不写 Cypher，不改动端口）
_RELATION_HINTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "has_symptom": ("疾病 → 症状（反向为症状 → 疾病）", ("DISEASE_SYMPTOMS", "SYMPTOM_DISEASES")),
    "acompany_with": ("疾病 → 并发疾病", ("DISEASE_COMPLICATION",)),
    "belongs_to": ("疾病 → 科室（18 类固定问答未覆盖，可作科室推荐扩展）", ()),
    "command_drug": ("疾病 → 常用/必需药品（反向可支撑药品—疾病）", ("DISEASE_DRUGS", "DRUG_DISEASES")),
    "recommand_drug": ("疾病 → 推荐药品（反向可支撑药品—疾病）", ("DISEASE_DRUGS", "DRUG_DISEASES")),
    "drugs_of": ("药品 → 生产商（18 类外；药品—疾病需由 command_drug/recommand_drug 反向查询）", ()),
    "do_eat": ("疾病 → 宜吃食品", ("DISEASE_RECOMMENDED_FOOD", "FOOD_DISEASES_RECOMMENDED")),
    "recommand_eat": ("疾病 → 推荐宜吃食品", ("DISEASE_RECOMMENDED_FOOD", "FOOD_DISEASES_RECOMMENDED")),
    "no_eat": ("疾病 → 忌吃食品", ("DISEASE_AVOID_FOOD", "FOOD_DISEASES_RESTRICTED")),
    "need_check": ("疾病 → 检查项目（反向为检查 → 疾病）", ("DISEASE_EXAMS", "EXAM_DISEASES")),
}

# 疾病节点属性 → 属性类问答的初步建议；未命中的属性标记为"待确认"
_PROPERTY_HINTS: dict[str, str] = {
    "cause": "DISEASE_CAUSE",
    "病因": "DISEASE_CAUSE",
    "prevent": "DISEASE_PREVENTION",
    "预防": "DISEASE_PREVENTION",
    "cure_lasttime": "DISEASE_TREATMENT_PERIOD",
    "治疗周期": "DISEASE_TREATMENT_PERIOD",
    "cure_way": "DISEASE_TREATMENT",
    "治疗": "DISEASE_TREATMENT",
    "cured_prob": "DISEASE_CURE",
    "cure_prob": "DISEASE_CURE",
    "治愈率": "DISEASE_CURE",
    "easy_get": "DISEASE_SUSCEPTIBLE",
    "易感人群": "DISEASE_SUSCEPTIBLE",
    "desc": "DISEASE_DESC",
    "描述": "DISEASE_DESC",
}


def render_relation_mapping_markdown(report: GraphSchemaReport) -> str:
    lines: list[str] = [
        "# 图谱关系 → 18 类固定问答 初步映射表（S2-1）",
        "",
        "> **状态：初步建议，未定稿。** 方向取自本次只读探查结果；S4 会逐类用样例问题",
        "> 跑通并确认后再写 Cypher 模板。关系名一律按库中原始拼写使用。",
        "",
        "## 1. 关系映射建议",
        "",
        "| 关系（库中字面） | 实际方向（探查结果） | 建议对应的问答类型 | 备注 |",
        "|---|---|---|---|",
    ]
    by_name = {r.name: r for r in report.relations}
    for rel, (meaning, query_types) in _RELATION_HINTS.items():
        schema = by_name.get(rel)
        if schema and schema.combos:
            top = schema.combos[0]
            direction = f"`{top[0]}` → `{top[1]}`（{top[2]} 条）"
        elif schema:
            direction = "（库中无实例）"
        else:
            direction = "（本次未探查到该关系）"
        qt = "、".join(f"`{q}`" for q in query_types) or "—（18 类外）"
        lines.append(f"| `{rel}` | {direction} | {qt} | {meaning} |")
    lines.extend(
        [
            "",
            "> 库中实际存在但上表未列出的关系，会在 S4 逐类验证时补充；本表不臆造关系。",
            "",
            "## 2. 疾病节点属性 → 属性类问答建议",
            "",
            "| 属性 | 建议问答类型 |",
            "|---|---|",
        ]
    )
    disease = next((l for l in report.labels if l.label == "Disease"), None)
    if disease:
        for prop in disease.properties:
            hint = _PROPERTY_HINTS.get(prop)
            lines.append(f"| `{prop}` | `{hint}` |" if hint else f"| `{prop}` | 待确认（属性类问答或仅作展示） |")
    else:
        lines.append("| （未探查到 Disease 标签） | — |")
    lines.extend(
        [
            "",
            "## 3. 需要 S4 验证的开放项",
            "",
            "1. 探查已确认 `drugs_of` 是 `Drug → Producer`（药品 → 生产商），**不是**药品 → 疾病；" + \
                "「药品—疾病」只能由 `command_drug` / `recommand_drug` 反向查询得到。" + \
                "需确认这两个关系在语义上是否都要纳入「疾病—药品」。",
            "2. `do_eat` / `recommand_eat` 与 `no_eat` 是否同时覆盖宜吃/忌吃，" + \
                "以及 10.1 限制语义如何通过关系过滤。",
            "3. 属性类问答（病因 / 预防 / 治疗周期 / 治疗方式 / 治愈 / 易感人群 / 描述）" + \
                "实际落在哪个标签的哪些属性上，需按样例值逐类确认。",
            "4. `belongs_to` 是否用于科室类扩展问答（当前 18 类固定问答未覆盖）。",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> None:
    settings = get_settings()
    client = Neo4jReadOnlyClient(settings)
    try:
        if not client.ping():
            raise InfrastructureError("Neo4j 不可用，无法执行 schema 探查。")
        report = GraphSchemaProbe(client).run()
        DOCS_DIR.mkdir(parents=True, exist_ok=True)
        (DOCS_DIR / "图谱Schema.md").write_text(render_schema_markdown(report), encoding="utf-8")
        (DOCS_DIR / "图谱关系映射表.md").write_text(
            render_relation_mapping_markdown(report), encoding="utf-8"
        )
        print(
            f"探查完成：{len(report.labels)} 个标签 / {len(report.relations)} 种关系 / "
            f"节点 {report.total_nodes_before} → {report.total_nodes_after}（零写入）"
        )
    finally:
        client.close()


if __name__ == "__main__":
    main()

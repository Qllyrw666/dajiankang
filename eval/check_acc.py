"""S7：ACC-001~036 可执行验收矩阵校验与对照表生成。

「可执行」的含义：矩阵里的每条证据都能被机器解析到真实对象——
- `pytest` 证据：文件存在，且函数 / 类方法在 AST 里真实存在；
- `eval_case` 证据：用例 id 在 `eval/cases/qa_cases.jsonl` 中；
- `smoke` 证据：id 在 `eval/smoke_checks.py` 注册；
- `manual` 证据：必须在该条 note 写明复核方式。

任何一条证据失效，校验即失败——避免「文档写了、代码早改了」。

用法::

    py -3.12 eval/check_acc.py              # 校验 + 生成对照表
    py -3.12 eval/check_acc.py --strict     # 还要求 36 条全部 pass
    py -3.12 eval/check_acc.py --no-write   # 只校验
"""

from __future__ import annotations

import argparse
import ast
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

# 允许 `py -3.12 eval/check_acc.py` 直接运行
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.settings import PROJECT_ROOT  # noqa: E402

from eval.evaluator import load_cases  # noqa: E402
from eval.smoke_checks import smoke_ids  # noqa: E402

__all__ = [
    "DEFAULT_MATRIX_PATH",
    "DEFAULT_TABLE_PATH",
    "EXPECTED_IDS",
    "VALID_CONCLUSIONS",
    "load_matrix",
    "validate_matrix",
    "render_table",
    "write_table",
]

DEFAULT_MATRIX_PATH = PROJECT_ROOT / "eval" / "acc_matrix.yaml"
DEFAULT_TABLE_PATH = PROJECT_ROOT / "eval" / "ACC验收对照表.md"
EXPECTED_IDS = tuple(f"ACC-{index:03d}" for index in range(1, 37))
VALID_CONCLUSIONS = ("pass", "partial", "gap")
_SECTIONS = ("16.1", "16.2", "16.3", "16.4", "16.5", "16.6")


@dataclass
class Problem:
    """一条校验问题。"""

    acc_id: str
    message: str

    def __str__(self) -> str:
        return f"{self.acc_id}: {self.message}"


def load_matrix(path: Path | None = None) -> dict[str, Any]:
    file = Path(path or DEFAULT_MATRIX_PATH)
    if not file.exists():
        raise FileNotFoundError(f"验收矩阵不存在: {file}")
    data = yaml.safe_load(file.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ValueError("验收矩阵格式错误：缺少 items 列表")
    return data


def _resolve_pytest_ref(ref: str) -> str | None:
    """校验 pytest nodeid；返回错误信息，None 表示有效。"""
    parts = ref.split("::")
    if len(parts) not in (2, 3):
        return f"pytest 证据格式应为 文件::函数（或 文件::类::方法），实际 {ref!r}"
    rel, names = parts[0], parts[1:]
    file = PROJECT_ROOT / rel
    if not file.is_file():
        return f"pytest 证据文件不存在: {rel}"
    if not rel.startswith("tests/"):
        return f"pytest 证据必须位于 tests/ 下: {rel}"
    try:
        tree = ast.parse(file.read_text(encoding="utf-8"))
    except SyntaxError:
        return f"pytest 证据文件无法解析: {rel}"

    if len(names) == 1:
        func = names[0]
        exists = any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func
            for node in tree.body
        )
        return None if exists else f"{rel} 中不存在函数 {func}"

    cls, method = names
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == cls:
            exists = any(
                isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name == method
                for child in node.body
            )
            return None if exists else f"{rel}::{cls} 中不存在方法 {method}"
    return f"{rel} 中不存在类 {cls}"


def validate_matrix(matrix: dict[str, Any]) -> list[Problem]:
    """结构 + 证据有效性校验；返回全部问题（不短路，便于一次修完）。"""
    items = matrix.get("items") or []
    problems: list[Problem] = []

    ids = [str(item.get("id") or "") for item in items]
    if len(ids) != len(EXPECTED_IDS):
        problems.append(Problem("MATRIX", f"条目数应为 {len(EXPECTED_IDS)}，实际 {len(ids)}"))
    if sorted(ids) != list(EXPECTED_IDS):
        missing = sorted(set(EXPECTED_IDS) - set(ids))
        extra = sorted(set(ids) - set(EXPECTED_IDS))
        problems.append(Problem("MATRIX", f"编号不完整/多余：缺失 {missing}，多余 {extra}"))
    if len(set(ids)) != len(ids):
        problems.append(Problem("MATRIX", "存在重复编号"))

    try:
        case_ids = {case["id"] for case in load_cases()}
    except (FileNotFoundError, ValueError) as exc:
        problems.append(Problem("MATRIX", f"评估用例集不可用: {exc}"))
        case_ids = set()
    valid_smoke = set(smoke_ids())

    for item in items:
        acc_id = str(item.get("id") or "UNKNOWN")
        for field in ("title", "criterion", "section", "implementation", "evidence", "conclusion", "note"):
            if not item.get(field):
                problems.append(Problem(acc_id, f"缺少字段 {field}"))

        section = str(item.get("section") or "")
        if section and not section.startswith(_SECTIONS):
            problems.append(Problem(acc_id, f"section 非法: {section!r}"))

        conclusion = str(item.get("conclusion") or "")
        if conclusion and conclusion not in VALID_CONCLUSIONS:
            problems.append(Problem(acc_id, f"conclusion 非法: {conclusion!r}（允许 {VALID_CONCLUSIONS}）"))

        for rel in item.get("implementation") or []:
            if not (PROJECT_ROOT / str(rel)).is_file():
                problems.append(Problem(acc_id, f"实现路径不存在: {rel}"))

        evidence = item.get("evidence") or []
        if not evidence:
            problems.append(Problem(acc_id, "至少需要一条证据"))
            continue
        automated = 0
        for entry in evidence:
            if not isinstance(entry, dict):
                problems.append(Problem(acc_id, f"证据格式错误: {entry!r}"))
                continue
            kind = str(entry.get("type") or "")
            ref = str(entry.get("ref") or "")
            if not ref:
                problems.append(Problem(acc_id, "证据缺少 ref"))
                continue
            if kind == "pytest":
                automated += 1
                message = _resolve_pytest_ref(ref)
                if message:
                    problems.append(Problem(acc_id, message))
            elif kind == "eval_case":
                automated += 1
                if ref not in case_ids:
                    problems.append(Problem(acc_id, f"评估用例不存在: {ref}"))
            elif kind == "smoke":
                automated += 1
                if ref not in valid_smoke:
                    problems.append(Problem(acc_id, f"横向 smoke 未注册: {ref}"))
            elif kind == "manual":
                if not str(item.get("note") or "").strip():
                    problems.append(Problem(acc_id, "manual 证据必须在 note 写明复核方式"))
            else:
                problems.append(Problem(acc_id, f"未知证据类型: {kind!r}"))
        if automated == 0:
            problems.append(Problem(acc_id, "至少需要一条自动化证据（pytest / eval_case / smoke）"))

    return problems


_MARK = {"pass": "✅ 通过", "partial": "⚠️ 部分", "gap": "❌ 缺口"}


def render_table(matrix: dict[str, Any]) -> str:
    """生成 ACC 验收对照表（按 16.1~16.6 分组）。"""
    items = matrix.get("items") or []
    counts = {key: sum(1 for item in items if item.get("conclusion") == key) for key in VALID_CONCLUSIONS}
    lines = [
        "# S7 ACC-001~036 验收对照表",
        "",
        f"> 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}　"
        f"来源：`{matrix.get('source', '需求规格说明书第 16 章')}`",
        "> 本表由 `eval/check_acc.py` 从 `eval/acc_matrix.yaml` 生成；"
        "所有证据引用均已校验到真实代码/用例。",
        "",
        "## 一、汇总",
        "",
        "| 总数 | 通过 | 部分通过 | 缺口 |",
        "|---|---|---|---|",
        f"| {len(items)} | {counts['pass']} | {counts['partial']} | {counts['gap']} |",
        "",
    ]
    for section in _SECTIONS:
        rows = [item for item in items if str(item.get("section") or "").startswith(section)]
        if not rows:
            continue
        title = str(rows[0].get("section"))
        lines += [
            f"## {title}",
            "",
            "| 编号 | 验收项目 | 通过标准 | 结论 | 证据 |",
            "|---|---|---|---|---|",
        ]
        for item in rows:
            evidence = "<br>".join(
                f"`{entry.get('type')}` {entry.get('ref')}" for entry in item.get("evidence") or []
            )
            lines.append(
                f"| {item.get('id')} | {item.get('title')} | {item.get('criterion')} "
                f"| {_MARK.get(str(item.get('conclusion')), str(item.get('conclusion')))} | {evidence} |"
            )
        lines.append("")
    return "\n".join(lines)


def write_table(matrix: dict[str, Any], path: Path | None = None) -> Path:
    target = Path(path or DEFAULT_TABLE_PATH)
    target.write_text(render_table(matrix), encoding="utf-8")
    return target


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ACC-001~036 验收矩阵校验")
    parser.add_argument("--matrix", type=Path, default=DEFAULT_MATRIX_PATH)
    parser.add_argument("--out", type=Path, default=DEFAULT_TABLE_PATH)
    parser.add_argument("--no-write", action="store_true", help="只校验，不生成对照表")
    parser.add_argument("--strict", action="store_true", help="要求 36 条全部为 pass")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        matrix = load_matrix(args.matrix)
    except (FileNotFoundError, ValueError, yaml.YAMLError) as exc:
        print(f"[ACC] 矩阵加载失败: {exc}", file=sys.stderr)
        return 2

    problems = validate_matrix(matrix)
    items = matrix.get("items") or []
    print(f"[ACC] 条目: {len(items)}　问题: {len(problems)}")
    for problem in problems:
        print(f"  - {problem}")
    if args.strict:
        not_pass = [str(item.get("id")) for item in items if item.get("conclusion") != "pass"]
        if not_pass:
            print(f"[ACC] strict 模式：以下条目未通过 {not_pass}", file=sys.stderr)

    if not args.no_write and not problems:
        print(f"[ACC] 对照表: {write_table(matrix, args.out)}")

    if problems:
        return 1
    if args.strict and any(item.get("conclusion") != "pass" for item in items):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

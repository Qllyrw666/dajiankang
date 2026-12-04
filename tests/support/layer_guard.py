"""分层依赖守卫（AST 版）。

为什么不用正则：正则只能覆盖 ``from contexts.medical_qa.infrastructure.x import Y``
一种写法；以下写法全部漏检（评审实测）：

- ``import contexts.medical_qa.infrastructure.document_store``
- ``from ..infrastructure.document_store import DocumentStore``（相对导入）
- ``from contexts.medical_qa import infrastructure``（子模块别名）

硬约束（来自评审 H-1）：

1. ``scan()`` 必须接受 ``root``，禁止内部硬编码 ``PROJECT_ROOT``，
   否则负向自检无法在 ``tmp_path`` 构造镜像目录；
2. ``scan()`` 返回扫描文件数，并内置三层断言（目录存在 / 非空 / 不低于下限），
   杜绝「目录改名 / 扫描为空仍然绿」；
3. ``ast.walk`` 天然覆盖函数内延迟 import 与 ``if TYPE_CHECKING:`` 内的 import。

已知盲区（不修复，登记备查）：
``__init__.py`` 的 re-export 造成的间接越层（A → __init__ → infrastructure）
单文件 AST 看不到；需要时另加「__init__ 只允许 re-export 白名单模块」断言。
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

LAYER_ROOT: tuple[str, ...] = ("contexts", "medical_qa")

# 各层模块数下限（只增不减：新增文件不影响，误删/改名会立刻变红）
MIN_FILES: dict[str, int] = {
    "domain": 9,
    "application": 5,
    "fallback": 2,
    "interfaces": 7,
}

# 当前层禁止 import 的目标前缀（跨层反向依赖）
FORBIDDEN: dict[str, tuple[str, ...]] = {
    "domain": (
        "contexts.medical_qa.infrastructure",
        "contexts.medical_qa.interfaces",
        "contexts.medical_qa.application",
        "contexts.medical_qa.fallback",
        "contexts.medical_qa.composition",
        "scripts",
        "eval",
        "config",
    ),
    "application": (
        "contexts.medical_qa.infrastructure",
        "contexts.medical_qa.interfaces",
        "contexts.medical_qa.composition",
        "scripts",
        "eval",
    ),
    "fallback": (
        "contexts.medical_qa.infrastructure",
        "contexts.medical_qa.interfaces",
        "contexts.medical_qa.composition",
        "scripts",
        "eval",
    ),
    "interfaces": (
        "contexts.medical_qa.infrastructure",
        "scripts",
        "eval",
    ),
}

# 例外：接口层允许引用异常契约类型，但不得依赖适配器实现
ALLOWED: dict[str, tuple[str, ...]] = {
    "interfaces": ("contexts.medical_qa.infrastructure.errors",),
}

# 内部层不得直接依赖的外部框架。application/fallback 允许编排框架 langgraph，
# 但不得直连数据库/向量库/HTTP 框架（与改造前的两条正则口径保持一致）。
EXTERNAL: dict[str, tuple[str, ...]] = {
    "domain": (
        "redis",
        "fakeredis",
        "langgraph",
        "langchain",
        "langchain_core",
        "langchain_openai",
        "neo4j",
        "pymilvus",
        "fastapi",
        "starlette",
    ),
    "application": (
        "redis",
        "fakeredis",
        "neo4j",
        "pymilvus",
        "langchain_openai",
        "fastapi",
        "starlette",
    ),
    "fallback": (
        "redis",
        "fakeredis",
        "neo4j",
        "pymilvus",
        "langchain_openai",
        "fastapi",
        "starlette",
    ),
}


@dataclass(frozen=True)
class Violation:
    """一条依赖违规。"""

    path: str
    module: str
    kind: str  # "layer"（跨层反向） | "external"（外部框架）

    def __str__(self) -> str:  # pragma: no cover - 仅用于断言信息
        return f"{self.path}: {self.kind} {self.module}"


def layer_dir(layer: str, root: Path) -> Path:
    return root.joinpath(*LAYER_ROOT, layer)


def deps_of(path: Path, root: Path) -> set[str]:
    """返回一个模块的绝对化依赖模块名集合（含 ``from X import Y`` 的 X.Y）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    pkg = list(path.relative_to(root).parent.parts)
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:  # 相对导入：level=1 当前包，level=2 上一级
                keep = len(pkg) - (node.level - 1)
                if keep <= 0:
                    continue
                base = ".".join(pkg[:keep] + ([base] if base else []))
            if not base:
                continue
            out.add(base)
            out.update(f"{base}.{alias.name}" for alias in node.names if alias.name != "*")
    return out


def _match(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(prefix + ".")


def _is_forbidden(layer: str, module: str) -> bool:
    if any(_match(module, ok) for ok in ALLOWED.get(layer, ())):
        return False
    return any(_match(module, bad) for bad in FORBIDDEN[layer])


def _is_external(layer: str, module: str) -> bool:
    return module.split(".")[0] in EXTERNAL.get(layer, ())


def scan(
    layer: str,
    root: Path,
    *,
    min_files: int | None = None,
) -> tuple[int, list[Violation]]:
    """扫描一层，返回 ``(扫描文件数, 违规列表)``。

    ``min_files`` 默认取 :data:`MIN_FILES`；负向自检可传 1 以避免先撞下限断言。
    目录不存在 / 扫描为空 / 低于下限 一律 ``AssertionError``（宁可红，不可空转）。
    """
    if layer not in MIN_FILES:
        raise KeyError(f"未知层: {layer}")

    directory = layer_dir(layer, root)
    assert directory.is_dir(), f"层目录不存在: {directory}"

    files = sorted(directory.glob("*.py"))
    expected = MIN_FILES[layer] if min_files is None else min_files
    assert files, f"{layer} 层扫描为空（{directory}），守护会空转"
    assert len(files) >= expected, (
        f"{layer} 层只扫描到 {len(files)} 个模块，低于下限 {expected}（{directory}）"
    )

    violations: list[Violation] = []
    for path in files:
        rel = path.relative_to(root).as_posix()
        for module in sorted(deps_of(path, root)):
            if _is_forbidden(layer, module):
                violations.append(Violation(rel, module, "layer"))
            elif layer != "interfaces" and _is_external(layer, module):
                violations.append(Violation(rel, module, "external"))
    return len(files), violations


def assert_clean(layer: str, root: Path, *, min_files: int | None = None) -> int:
    """扫描并断言无违规，返回扫描文件数（供用例再做下限断言）。"""
    count, violations = scan(layer, root, min_files=min_files)
    assert not violations, "；".join(str(v) for v in violations)
    return count

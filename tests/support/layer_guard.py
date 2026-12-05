"""分层依赖守卫（AST 版，支持多限界上下文）。

为什么不用正则：正则只能覆盖 ``from contexts.medical_qa.infrastructure.x import Y``
一种写法；以下写法全部漏检（评审实测）：

- ``import contexts.medical_qa.infrastructure.document_store``
- ``from ..infrastructure.document_store import DocumentStore``（相对导入）
- ``from contexts.medical_qa import infrastructure``（子模块别名）

硬约束（来自评审 H-1）：

1. ``scan()`` / ``scan_context()`` 必须接受 ``root``，禁止内部硬编码 ``PROJECT_ROOT``，
   否则负向自检无法在 ``tmp_path`` 构造镜像目录；
2. 扫描返回文件数，并内置三层断言（目录存在 / 非空 / 不低于下限），
   杜绝「目录改名 / 扫描为空仍然绿」；
3. ``ast.walk`` 天然覆盖函数内延迟 import 与 ``if TYPE_CHECKING:`` 内的 import。

A0 多上下文改造：

- 下限与规则按 ``(context, layer)`` 组织：:data:`FLOORS` / :data:`RULES`；
- :func:`scan_context` 是**显式上下文**入口（新增上下文一律用它）；
- :func:`scan` 保留既有签名，按 ``root`` 推断上下文（``medical_qa`` 优先，
  唯一候选时取该候选），既有调用点零改动；
- :data:`MIN_FILES` 是 ``FLOORS["medical_qa"]`` 的**同一对象**别名，
  :data:`FORBIDDEN` / :data:`ALLOWED` / :data:`EXTERNAL` 同理，
  因此既有 4 个测试文件的断言与下限口径完全不变；
- 未在 :data:`FLOORS` 登记的上下文一律 ``AssertionError``（宁可红，不可空转）。

已知盲区（不修复，登记备查）：
``__init__.py`` 的 re-export 造成的间接越层（A → __init__ → infrastructure）
单文件 AST 看不到；需要时另加「__init__ 只允许 re-export 白名单模块」断言。
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

LAYER_ROOT: tuple[str, ...] = ("contexts", "medical_qa")

#: 未显式指定上下文时的默认上下文（保持既有 ``scan(layer, root)`` 行为）。
DEFAULT_CONTEXT = "medical_qa"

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

# --------------------------------------------------------------------------- ops_console

#: 管理后台（运维控制台）的模块数下限：落地后按实际打底，只增不减。
OPS_MIN_FILES: dict[str, int] = {
    "domain": 4,
    "application": 6,
    "interfaces": 5,
    # infrastructure 只做反向依赖扫描（不设「必须有多少模块」以外的语义约束）
    "infrastructure": 1,
}

#: 跨上下文只允许：ops_console → contexts.medical_qa.domain，
#: 以及共享契约 contexts.medical_qa.interfaces.schemas / .errors。
_SHARED_CONTRACTS: tuple[str, ...] = (
    "contexts.medical_qa.interfaces.schemas",
    "contexts.medical_qa.interfaces.errors",
)

OPS_FORBIDDEN: dict[str, tuple[str, ...]] = {
    "domain": (
        "contexts.ops_console.application",
        "contexts.ops_console.interfaces",
        "contexts.ops_console.infrastructure",
        "contexts.ops_console.composition",
        "contexts.medical_qa.application",
        "contexts.medical_qa.infrastructure",
        "contexts.medical_qa.interfaces",
        "contexts.medical_qa.fallback",
        "contexts.medical_qa.composition",
        "scripts",
        "eval",
        "config",
    ),
    "application": (
        "contexts.ops_console.interfaces",
        "contexts.ops_console.infrastructure",
        "contexts.ops_console.composition",
        "contexts.medical_qa.infrastructure",
        "contexts.medical_qa.interfaces",
        "contexts.medical_qa.composition",
        "contexts.medical_qa.fallback",
        "scripts",
        "eval",
    ),
    "interfaces": (
        "contexts.ops_console.infrastructure",
        "contexts.medical_qa.infrastructure",
        "scripts",
        "eval",
    ),
    "infrastructure": (
        "contexts.ops_console.application",
        "contexts.ops_console.interfaces",
        "contexts.medical_qa.infrastructure",
        "contexts.medical_qa.application",
        "contexts.medical_qa.interfaces",
        "contexts.medical_qa.fallback",
        "contexts.medical_qa.composition",
        "scripts",
        "eval",
    ),
}

OPS_ALLOWED: dict[str, tuple[str, ...]] = {
    "application": _SHARED_CONTRACTS,
    "interfaces": _SHARED_CONTRACTS,
}

OPS_EXTERNAL: dict[str, tuple[str, ...]] = {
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
        "sqlite3",
    ),
    "application": (
        "redis",
        "fakeredis",
        "neo4j",
        "pymilvus",
        "langchain_openai",
        "fastapi",
        "starlette",
        "sqlite3",
    ),
}

# --------------------------------------------------------------------------- 注册表

#: 上下文 → 各层模块数下限。``MIN_FILES`` 与 ``FLOORS["medical_qa"]`` 是同一对象。
FLOORS: dict[str, dict[str, int]] = {
    "medical_qa": MIN_FILES,
    "ops_console": OPS_MIN_FILES,
}


def _rules_of(
    forbidden: Mapping[str, tuple[str, ...]],
    allowed: Mapping[str, tuple[str, ...]],
    external: Mapping[str, tuple[str, ...]],
) -> dict[str, dict[str, tuple[str, ...]]]:
    return {
        layer: {
            "forbidden": tuple(forbidden.get(layer, ())),
            "allowed": tuple(allowed.get(layer, ())),
            "external": tuple(external.get(layer, ())),
        }
        for layer in forbidden
    }


#: 上下文 → 各层依赖规则（forbidden / allowed / external）。
RULES: dict[str, dict[str, dict[str, tuple[str, ...]]]] = {
    "medical_qa": _rules_of(FORBIDDEN, ALLOWED, EXTERNAL),
    "ops_console": _rules_of(OPS_FORBIDDEN, OPS_ALLOWED, OPS_EXTERNAL),
}


@dataclass(frozen=True)
class Violation:
    """一条依赖违规。"""

    path: str
    module: str
    kind: str  # "layer"（跨层反向） | "external"（外部框架）

    def __str__(self) -> str:  # pragma: no cover - 仅用于断言信息
        return f"{self.path}: {self.kind} {self.module}"


def layer_dir(layer: str, root: Path, context: str = DEFAULT_CONTEXT) -> Path:
    return root.joinpath("contexts", context, layer)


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


def _is_forbidden(context: str, layer: str, module: str) -> bool:
    rules = RULES[context][layer]
    if any(_match(module, ok) for ok in rules["allowed"]):
        return False
    return any(_match(module, bad) for bad in rules["forbidden"])


def _is_external(context: str, layer: str, module: str) -> bool:
    return module.split(".")[0] in RULES[context][layer]["external"]


def contexts_in(root: Path) -> list[str]:
    """``root/contexts`` 下的上下文目录名（不存在时返回空列表）。

    只认**含 Python 模块**的目录（自身或下一层有 ``*.py``），因此
    ``__pycache__`` 与空占位目录（例如仓库里遗留的空目录）不算上下文 ——
    它们没有代码，守护也无从扫描；真正的「新增上下文忘记登记」一定会被
    扩散禁令测试抓住。
    """
    base = root.joinpath("contexts")
    if not base.is_dir():
        return []
    names: list[str] = []
    for item in sorted(base.iterdir(), key=lambda p: p.name):
        if not item.is_dir() or item.name == "__pycache__":
            continue
        if any(item.glob("*.py")) or any(item.glob("*/*.py")):
            names.append(item.name)
    return names


def resolve_context(layer: str, root: Path) -> str:
    """按 ``root`` 推断上下文：``medical_qa`` 优先，其次唯一候选。

    - 镜像目录里只有一个上下文含该层 → 取它（未登记则由调用方 AssertionError）；
    - 多个上下文都含该层 → 歧义，要求显式 :func:`scan_context`；
    - 没有任何上下文含该层 → 回落默认上下文（随后触发「层目录不存在」）。
    """
    names = contexts_in(root)
    if DEFAULT_CONTEXT in names and layer_dir(layer, root, DEFAULT_CONTEXT).is_dir():
        return DEFAULT_CONTEXT
    with_layer = [name for name in names if layer_dir(layer, root, name).is_dir()]
    if len(with_layer) == 1:
        return with_layer[0]
    if len(with_layer) > 1:
        raise AssertionError(
            f"多个上下文都包含 {layer} 层（{', '.join(with_layer)}），请用 scan_context() 显式指定"
        )
    if not names:
        return DEFAULT_CONTEXT
    return DEFAULT_CONTEXT if DEFAULT_CONTEXT in names else names[0]


def scan_context(
    context: str,
    layer: str,
    root: Path,
    *,
    floors: Mapping[str, int] | None = None,
    min_files: int | None = None,
) -> tuple[int, list[Violation]]:
    """显式上下文扫描，返回 ``(扫描文件数, 违规列表)``。

    ``floors`` 可按层覆盖下限；``min_files`` 是单层覆盖（负向自检用）。
    目录不存在 / 扫描为空 / 低于下限 / 上下文未登记 一律抛错（宁可红，不可空转）。
    """
    if context not in FLOORS:
        raise AssertionError(
            f"未登记的上下文: {context}（请先在 FLOORS 与 RULES 中登记）"
        )
    context_floors = FLOORS[context]
    if layer not in context_floors:
        raise KeyError(f"未知层: {layer}")
    if layer not in RULES[context]:
        raise AssertionError(f"上下文 {context} 的 {layer} 层缺少依赖规则（会在 RULES 中漏配）")

    directory = layer_dir(layer, root, context)
    assert directory.is_dir(), f"层目录不存在: {directory}"

    files = sorted(directory.glob("*.py"))
    if min_files is not None:
        expected = int(min_files)
    elif floors is not None and layer in floors:
        expected = int(floors[layer])
    else:
        expected = int(context_floors[layer])
    assert files, f"{layer} 层扫描为空（{directory}），守护会空转"
    assert len(files) >= expected, (
        f"{layer} 层只扫描到 {len(files)} 个模块，低于下限 {expected}（{directory}）"
    )

    violations: list[Violation] = []
    for path in files:
        rel = path.relative_to(root).as_posix()
        for module in sorted(deps_of(path, root)):
            if _is_forbidden(context, layer, module):
                violations.append(Violation(rel, module, "layer"))
            elif layer != "interfaces" and _is_external(context, layer, module):
                violations.append(Violation(rel, module, "external"))
    return len(files), violations


def scan(
    layer: str,
    root: Path,
    *,
    floors: Mapping[str, int] | None = None,
    min_files: int | None = None,
) -> tuple[int, list[Violation]]:
    """扫描一层（按 ``root`` 推断上下文），返回 ``(扫描文件数, 违规列表)``。

    ``min_files`` 默认取该上下文登记的下限；负向自检可传 1 以避免先撞下限断言。
    新增上下文请改用 :func:`scan_context` 显式指定。
    """
    return scan_context(
        resolve_context(layer, root), layer, root, floors=floors, min_files=min_files
    )


def assert_clean(
    layer: str,
    root: Path,
    *,
    floors: Mapping[str, int] | None = None,
    min_files: int | None = None,
    context: str | None = None,
) -> int:
    """扫描并断言无违规，返回扫描文件数（供用例再做下限断言）。"""
    target = context or resolve_context(layer, root)
    count, violations = scan_context(
        target, layer, root, floors=floors, min_files=min_files
    )
    assert not violations, "；".join(str(v) for v in violations)
    return count

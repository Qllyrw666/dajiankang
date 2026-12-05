"""前端 ``adminTypes.ts`` ↔ 后端 Pydantic 契约：字段名与枚举**逐项锁死**（A1 起）。

为什么需要：
- 前端类型是「唯一类型真源」，后端 DTO 是接口契约；两边各写一遍必然漂移
  （上一版前端就因为可靠度/来源各写一遍，联调时全部显示异常）；
- 本测试**只读文件、不依赖 Node**：用正则解析 TS 的 ``export interface`` 与
  字符串联合类型，再与 ``contexts.ops_console.interfaces.schemas`` 的
  Pydantic 模型 / ``Literal`` 以及 ``domain.enums`` 逐项比对。

锁死规则：
1. 后端每个 DTO 在 ``adminTypes.ts`` 里必须有同名 ``interface``，
   且**后端字段一个都不能少**、顺序一致；比对前会展开 ``extends`` 继承链
   （如 ``TaskDetail extends TaskItem``），字段名以 ``Field.alias`` 为线上真名；
2. TS 多出来的字段只允许出现在 :data:`EXPECTED_TS_ONLY_FIELDS`（随阶段收缩）；
3. 尚未有后端 DTO 的 TS 类型必须登记在 :data:`EXPECTED_UNBOUND_INTERFACES`；
4. 枚举值必须与后端 ``Literal`` / 领域枚举**完全相等（含顺序）**；
   尚未落地的枚举登记在 :data:`EXPECTED_UNBOUND_ENUMS`；
5. 允许清单**必须收缩**：清单里的名字一旦在后端出现（或在 TS 里消失），测试立刻变红。

另锁 D5 形态：``adminFixtures.ts`` 用 ``satisfies`` 绑类型、四套数据齐备、
``admin.ts`` 与 ``adminMock.ts`` 导出函数集合一致、**禁止随机数据与真实个人信息**。

另锁 A1 演示账号：``config/demoAccounts.ts`` 的权限目录 / 角色授权与后端
``domain.policy`` 逐项一致，密码满足后端规则，账号集合与 mock 假数据一致
（否则 Mock 模式下登录永远失败或权限漂移）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, get_args, get_origin

import pytest
from pydantic import BaseModel

from contexts.ops_console.domain.enums import Role, TaskLane, TaskStatus, TaskType
from contexts.ops_console.domain.policy import PERMISSIONS, permissions_of, validate_password
from contexts.ops_console.interfaces import schemas as ops_schemas

pytestmark = pytest.mark.unit

_API_DIR = Path(__file__).resolve().parents[2] / "frontend" / "src" / "api"
_TYPES_PATH = _API_DIR / "adminTypes.ts"
_FIXTURES_PATH = _API_DIR / "adminFixtures.ts"
_MOCK_PATH = _API_DIR / "adminMock.ts"
_ADMIN_PATH = _API_DIR / "admin.ts"
_DEMO_PATH = _API_DIR.parent / "config" / "demoAccounts.ts"

# --------------------------------------------------------------------------- 允许清单

#: TS 已有、后端 DTO 尚未补齐的字段。A2~A6 全部落地后已清空：
#: 今后任何新增字段都必须同时改后端 DTO，不再有「先写前端」的豁免。
EXPECTED_TS_ONLY_FIELDS: dict[str, tuple[str, ...]] = {}

#: TS 已有、后端尚无同名 DTO 的 interface。A2~A6 已全部落地，
#: 只剩纯前端内部结构（不映射后端 DTO）。
EXPECTED_UNBOUND_INTERFACES: frozenset[str] = frozenset(
    {
        "AdminFixtures",
        "AdminMockContract",
    }
)

#: TS 已有、后端尚无 ``Literal`` / 领域枚举的字符串联合类型。
#: A2~A6 已全部收紧为 Literal，只剩纯前端套件名。
EXPECTED_UNBOUND_ENUMS: frozenset[str] = frozenset({"AdminFixtureName"})

#: TS 枚举 → 领域枚举（取值与顺序必须完全一致）。
DOMAIN_ENUM_BINDINGS: dict[str, Any] = {
    "AdminRole": Role,
    "TaskStatus": TaskStatus,
    "TaskLane": TaskLane,
    "TaskType": TaskType,
}

#: 纯前端内部结构（不映射后端 DTO，允许 camelCase 键名）。
FRONTEND_ONLY_INTERFACES: frozenset[str] = frozenset({"AdminFixtures", "AdminMockContract"})

_SNAKE_CASE = re.compile(r"^[a-z][a-z0-9_]*$")


# --------------------------------------------------------------------------- TS 解析


@dataclass(frozen=True)
class TsInterface:
    name: str
    extends: str | None
    fields: tuple[tuple[str, bool], ...]  # (字段名, 是否可选)

    @property
    def field_names(self) -> tuple[str, ...]:
        return tuple(name for name, _ in self.fields)


def _read(path: Path) -> str:
    assert path.exists(), f"缺少前端文件：{path}"
    return path.read_text(encoding="utf-8")


def _strip_comments(source: str) -> str:
    source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$", "", source)


_INTERFACE_RE = re.compile(r"export\s+interface\s+(\w+)(?:\s+extends\s+(\w+))?\s*\{(.*?)\n\}", re.S)
_FIELD_RE = re.compile(r"(?m)^\s*([A-Za-z_]\w*)\s*(\?)?\s*:")
_TYPE_RE = re.compile(r"export\s+type\s+(\w+)\s*=")
_EXPORT_FN_RE = re.compile(r"export\s+(?:async\s+)?function\s+(\w+)")


def parse_interfaces(source: str) -> dict[str, TsInterface]:
    """解析 ``export interface``（含 ``extends``、字段可选标记）。"""
    clean = _strip_comments(source)
    result: dict[str, TsInterface] = {}
    for name, extends, body in _INTERFACE_RE.findall(clean):
        fields = tuple((field, bool(optional)) for field, optional in _FIELD_RE.findall(body))
        result[name] = TsInterface(name=name, extends=extends or None, fields=fields)
    return result


def parse_enums(source: str) -> dict[str, tuple[str, ...]]:
    """解析字符串联合类型（``export type X = 'a' | 'b'``，允许跨行）。"""
    clean = _strip_comments(source)
    result: dict[str, tuple[str, ...]] = {}
    for match in _TYPE_RE.finditer(clean):
        tail = clean[match.end() :]
        stops = [index for index in (tail.find("\nexport"), tail.find("\n\n"), tail.find(";")) if index != -1]
        body = tail[: min(stops) if stops else len(tail)]
        values = tuple(re.findall(r"'([^']*)'", body))
        residue = re.sub(r"'[^']*'", "", body).replace("|", "").strip()
        if values and not residue:  # 纯字符串联合才算枚举
            result[match.group(1)] = values
    return result


def parse_exported_functions(source: str) -> set[str]:
    return set(_EXPORT_FN_RE.findall(_strip_comments(source)))


# --------------------------------------------------------------------------- 后端契约


def backend_models() -> dict[str, tuple[str, ...]]:
    """``schemas.__all__`` 中的 Pydantic DTO → **线上字段名**（声明顺序）。

    以 ``Field.alias`` 为准：HTTP 层的键名是别名（如 ``ErrorFilter.from_`` 对外是
    ``from``），TS 字段必须与线上一致，而不是与 Python 属性名一致。
    """
    models: dict[str, tuple[str, ...]] = {}
    for name in ops_schemas.__all__:
        obj = getattr(ops_schemas, name)
        if isinstance(obj, type) and issubclass(obj, BaseModel):
            models[name] = tuple(
                field.alias or field_name for field_name, field in obj.model_fields.items()
            )
    return models


def backend_literals() -> dict[str, tuple[str, ...]]:
    """``schemas.__all__`` 中的 ``Literal`` 别名 → 取值（声明顺序）。"""
    literals: dict[str, tuple[str, ...]] = {}
    for name in ops_schemas.__all__:
        obj = getattr(ops_schemas, name)
        if get_origin(obj) is Literal:
            literals[name] = tuple(str(item) for item in get_args(obj))
    return literals


# --------------------------------------------------------------------------- 逐项比对


def resolve_fields(
    name: str,
    interfaces: dict[str, TsInterface],
    _seen: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """展开 ``extends`` 链后的字段顺序（父接口在前、子接口在后）。

    ``TaskDetail extends TaskItem`` 这类声明只写增量字段，直接比对 ``field_names``
    会把整张继承表误判为「缺少字段 + 顺序错乱」，因此比对前必须先展开。
    """
    ts = interfaces.get(name)
    if ts is None:
        return ()
    if ts.extends is None or ts.extends in _seen or ts.extends == name:
        return ts.field_names
    return (
        *resolve_fields(ts.extends, interfaces, (*_seen, name)),
        *ts.field_names,
    )


def contract_problems(
    *,
    interfaces: dict[str, TsInterface],
    enums: dict[str, tuple[str, ...]],
    models: dict[str, tuple[str, ...]],
    literals: dict[str, tuple[str, ...]],
    ts_only_fields: dict[str, tuple[str, ...]],
    unbound_interfaces: frozenset[str],
    unbound_enums: frozenset[str],
) -> list[str]:
    """返回契约漂移问题列表（空 = 完全一致）。纯函数，供正向与负向自检共用。"""
    problems: list[str] = []

    # 1) 后端 DTO ↔ TS interface：字段不缺失、顺序一致、多余字段必须在允许清单
    for name, fields in models.items():
        ts = interfaces.get(name)
        if ts is None:
            problems.append(f"后端 DTO {name} 在 adminTypes.ts 中没有同名 interface")
            continue
        ts_fields = resolve_fields(name, interfaces)
        missing = [field for field in fields if field not in ts_fields]
        if missing:
            problems.append(f"{name}: TS 缺少后端字段 {missing}")
        allowed = ts_only_fields.get(name, ())
        extra = [field for field in ts_fields if field not in fields and field not in allowed]
        if extra:
            problems.append(f"{name}: TS 多出未登记字段 {extra}")
        common = [field for field in ts_fields if field in fields]
        if common != list(fields):
            problems.append(f"{name}: 字段顺序与后端不一致（TS {common} vs 后端 {list(fields)}）")

    # 2) 允许清单必须收缩：字段一旦后端已实现，就不能再被豁免
    for name, allowed in ts_only_fields.items():
        if name not in interfaces:
            problems.append(f"允许清单失效：TS 中已不存在 {name}")
        for field in allowed:
            if field in models.get(name, ()):
                problems.append(f"允许清单未收缩：{name}.{field} 后端已实现，请删除豁免")

    # 3) TS interface 必须绑定后端 DTO，或登记在允许清单
    for name in interfaces:
        if name not in models and name not in unbound_interfaces:
            problems.append(f"TS interface {name} 未绑定后端 DTO，也未登记在允许清单")
    for name in unbound_interfaces:
        if name in models:
            problems.append(f"允许清单未收缩：{name} 后端已实现，请从清单删除")
        if name not in interfaces:
            problems.append(f"允许清单失效：TS 中已不存在 {name}")

    # 4) 枚举：与后端 Literal / 领域枚举完全相等（含顺序）
    for name, values in enums.items():
        if name in literals and values != literals[name]:
            problems.append(f"枚举 {name}: TS {values} != 后端 Literal {literals[name]}")
        domain_enum = DOMAIN_ENUM_BINDINGS.get(name)
        if domain_enum is not None:
            expected = tuple(item.value for item in domain_enum)
            if values != expected:
                problems.append(f"枚举 {name}: TS {values} != 领域枚举 {expected}")
        if name not in literals and domain_enum is None and name not in unbound_enums:
            problems.append(f"TS 枚举 {name} 未绑定后端，也未登记在允许清单")
    for name in unbound_enums:
        if name in literals or name in DOMAIN_ENUM_BINDINGS:
            problems.append(f"允许清单未收缩：枚举 {name} 后端已实现，请从清单删除")
        if name not in enums:
            problems.append(f"允许清单失效：TS 中已不存在枚举 {name}")

    return problems


# --------------------------------------------------------------------------- fixtures


@pytest.fixture(scope="module")
def ts_source() -> str:
    return _read(_TYPES_PATH)


@pytest.fixture(scope="module")
def interfaces(ts_source: str) -> dict[str, TsInterface]:
    return parse_interfaces(ts_source)


@pytest.fixture(scope="module")
def enums(ts_source: str) -> dict[str, tuple[str, ...]]:
    return parse_enums(ts_source)


@pytest.fixture(scope="module")
def models() -> dict[str, tuple[str, ...]]:
    return backend_models()


@pytest.fixture(scope="module")
def literals() -> dict[str, tuple[str, ...]]:
    return backend_literals()


@pytest.fixture(scope="module")
def problems(
    interfaces: dict[str, TsInterface],
    enums: dict[str, tuple[str, ...]],
    models: dict[str, tuple[str, ...]],
    literals: dict[str, tuple[str, ...]],
) -> list[str]:
    return contract_problems(
        interfaces=interfaces,
        enums=enums,
        models=models,
        literals=literals,
        ts_only_fields=EXPECTED_TS_ONLY_FIELDS,
        unbound_interfaces=EXPECTED_UNBOUND_INTERFACES,
        unbound_enums=EXPECTED_UNBOUND_ENUMS,
    )


# --------------------------------------------------------------------------- 正向锁死


def test_admin_types_is_parsable(interfaces, enums):
    """解析器自检：70 个 interface / 14 个枚举（数量变化必须同步本断言）。"""
    assert len(interfaces) == 70, sorted(interfaces)
    assert len(enums) == 14, sorted(enums)
    assert interfaces["MeResponse"].field_names == (
        "username",
        "display_name",
        "role",
        "permissions",
        "must_change_password",
    )
    assert interfaces["TaskDetail"].extends == "TaskItem"
    assert enums["AdminRole"] == ("admin", "maintainer", "employee")


def test_contract_has_no_drift(problems):
    """**核心锁死**：字段名与枚举与后端契约逐项一致（空 = 无漂移）。"""
    assert problems == [], "\n".join(problems)


def test_inherited_fields_are_resolved(interfaces, models):
    """``TaskDetail extends TaskItem``：比对前必须展开父接口字段。"""
    assert interfaces["TaskDetail"].extends == "TaskItem"
    assert resolve_fields("TaskDetail", interfaces) == models["TaskDetail"]


def test_alias_is_treated_as_wire_name(models):
    """``ErrorFilter.from_`` 线上字段名是 ``from``；契约以别名比对。"""
    assert "from" in models["ErrorFilter"]
    assert "from_" not in models["ErrorFilter"]


def test_every_backend_dto_has_ts_interface(models, interfaces):
    for name in models:
        assert name in interfaces, f"后端 DTO {name} 缺少前端类型"


def test_admin_role_locked_to_domain_enum_and_literal(enums, literals):
    assert literals["AdminRole"] == tuple(item.value for item in Role)
    assert enums["AdminRole"] == literals["AdminRole"]


def test_domain_enum_bindings_locked(enums):
    for name, domain_enum in DOMAIN_ENUM_BINDINGS.items():
        assert enums[name] == tuple(item.value for item in domain_enum), name


def test_allowlists_are_shrinking(models, literals, interfaces, enums):
    """允许清单里的每一项都仍然「真的还没实现」，否则必须删除。"""
    for name, allowed in EXPECTED_TS_ONLY_FIELDS.items():
        for field in allowed:
            assert field not in models.get(name, ()), f"{name}.{field} 已实现"
    for name in EXPECTED_UNBOUND_INTERFACES:
        assert name not in models, f"{name} 已实现"
        assert name in interfaces, f"{name} 已从前端消失"
    for name in EXPECTED_UNBOUND_ENUMS:
        assert name not in literals and name not in DOMAIN_ENUM_BINDINGS, f"{name} 已实现"
        assert name in enums, f"{name} 已从前端消失"


def test_ts_field_names_are_snake_case(interfaces):
    """字段名一律 snake_case（与数据库列同名，不做 camelCase 转换）。"""
    assert FRONTEND_ONLY_INTERFACES <= EXPECTED_UNBOUND_INTERFACES
    for name, ts in interfaces.items():
        if name in FRONTEND_ONLY_INTERFACES:
            continue
        for field in ts.field_names:
            assert _SNAKE_CASE.match(field), f"{name}.{field} 不是 snake_case"


def test_ts_enum_values_are_lowercase(enums):
    for name, values in enums.items():
        for value in values:
            assert value == value.lower(), f"{name} 取值 {value} 必须小写"


# --------------------------------------------------------------------------- 负向自检


def test_extra_ts_field_is_detected(interfaces, enums, models, literals):
    """负向自检：TS 偷偷多一个字段必须红。"""
    mutated = dict(interfaces)
    mutated["MeResponse"] = replace(
        interfaces["MeResponse"],
        fields=(*interfaces["MeResponse"].fields, ("nickname", False)),
    )
    found = contract_problems(
        interfaces=mutated,
        enums=enums,
        models=models,
        literals=literals,
        ts_only_fields=EXPECTED_TS_ONLY_FIELDS,
        unbound_interfaces=EXPECTED_UNBOUND_INTERFACES,
        unbound_enums=EXPECTED_UNBOUND_ENUMS,
    )
    assert any("MeResponse" in item and "nickname" in item for item in found), found


def test_missing_ts_field_is_detected(interfaces, enums, models, literals):
    """负向自检：TS 少一个后端字段必须红。"""
    mutated = dict(interfaces)
    mutated["MeResponse"] = replace(
        interfaces["MeResponse"],
        fields=tuple(item for item in interfaces["MeResponse"].fields if item[0] != "permissions"),
    )
    found = contract_problems(
        interfaces=mutated,
        enums=enums,
        models=models,
        literals=literals,
        ts_only_fields=EXPECTED_TS_ONLY_FIELDS,
        unbound_interfaces=EXPECTED_UNBOUND_INTERFACES,
        unbound_enums=EXPECTED_UNBOUND_ENUMS,
    )
    assert any("缺少后端字段" in item and "permissions" in item for item in found), found


def test_field_order_drift_is_detected(interfaces, enums, models, literals):
    """负向自检：字段顺序与后端不一致必须红。"""
    original = interfaces["LoginRequest"].fields
    mutated = dict(interfaces)
    mutated["LoginRequest"] = replace(interfaces["LoginRequest"], fields=(original[1], original[0]))
    found = contract_problems(
        interfaces=mutated,
        enums=enums,
        models=models,
        literals=literals,
        ts_only_fields=EXPECTED_TS_ONLY_FIELDS,
        unbound_interfaces=EXPECTED_UNBOUND_INTERFACES,
        unbound_enums=EXPECTED_UNBOUND_ENUMS,
    )
    assert any("顺序" in item and "LoginRequest" in item for item in found), found


def test_enum_value_drift_is_detected(interfaces, enums, models, literals):
    """负向自检：枚举多一个取值必须红。"""
    mutated = dict(enums)
    mutated["AdminRole"] = (*enums["AdminRole"], "superadmin")
    found = contract_problems(
        interfaces=interfaces,
        enums=mutated,
        models=models,
        literals=literals,
        ts_only_fields=EXPECTED_TS_ONLY_FIELDS,
        unbound_interfaces=EXPECTED_UNBOUND_INTERFACES,
        unbound_enums=EXPECTED_UNBOUND_ENUMS,
    )
    assert any("AdminRole" in item for item in found), found


def test_unlisted_ts_interface_is_detected(interfaces, enums, models, literals):
    """负向自检：新增一个未登记的 TS interface 必须红。"""
    mutated = dict(interfaces)
    mutated["SneakyType"] = TsInterface(name="SneakyType", extends=None, fields=(("id", False),))
    found = contract_problems(
        interfaces=mutated,
        enums=enums,
        models=models,
        literals=literals,
        ts_only_fields=EXPECTED_TS_ONLY_FIELDS,
        unbound_interfaces=EXPECTED_UNBOUND_INTERFACES,
        unbound_enums=EXPECTED_UNBOUND_ENUMS,
    )
    assert any("SneakyType" in item for item in found), found


def test_stale_allowlist_is_detected(interfaces, enums, models, literals):
    """负向自检：后端已实现却还留在允许清单里必须红（强制收缩）。"""
    found = contract_problems(
        interfaces=interfaces,
        enums=enums,
        models=models,
        literals=literals,
        ts_only_fields=EXPECTED_TS_ONLY_FIELDS,
        unbound_interfaces=EXPECTED_UNBOUND_INTERFACES | {"MeResponse"},
        unbound_enums=EXPECTED_UNBOUND_ENUMS,
    )
    assert any("未收缩" in item and "MeResponse" in item for item in found), found


# --------------------------------------------------------------------------- D5 形态锁死


def test_fixtures_bind_types_with_satisfies():
    source = _read(_FIXTURES_PATH)
    assert "satisfies Record<AdminFixtureName, AdminFixtures>" in source
    assert "export const ADMIN_FIXTURES" in source


def test_fixtures_cover_four_suites():
    source = _strip_comments(_read(_FIXTURES_PATH))
    block = source[source.index("export const ADMIN_FIXTURES") :]
    for suite in ("normal:", "empty:", "error:", "edge:"):
        assert suite in block, f"缺少假数据套件 {suite}"


def test_admin_and_mock_export_same_functions():
    """D5：``adminMock.ts`` 与 ``admin.ts`` 必须逐函数同名（签名由 typecheck 保障）。"""
    real = parse_exported_functions(_read(_ADMIN_PATH))
    mock = parse_exported_functions(_read(_MOCK_PATH))
    assert real, "admin.ts 没有解析到导出函数"
    assert real == mock, f"差异：仅 admin.ts {sorted(real - mock)} / 仅 mock {sorted(mock - real)}"


#: 契约只锁这三个写接口（读接口不扩，理由见 ``AdminMockContract`` 注释）
WRITE_ENDPOINT_NAMES = ("ingestDocuments", "createConfigRequest", "createToken")

_WRITE_SIGNATURE_RE = re.compile(
    r"export\s+async\s+function\s+(\w+)\s*(\([^)]*\))\s*:\s*Promise<([^>\n]+)>",
)


def parse_write_signatures(source: str) -> dict[str, tuple[str, str]]:
    """解析写接口的（参数表, 返回类型），空白归一化后用于逐字比对。"""
    signatures: dict[str, tuple[str, str]] = {}
    for name, params, returns in _WRITE_SIGNATURE_RE.findall(_strip_comments(source)):
        if name in WRITE_ENDPOINT_NAMES:
            signatures[name] = (re.sub(r"\s+", " ", params).strip(), returns.strip())
    return signatures


def test_mock_write_signatures_match_admin():
    """D5：三个写接口的 mock 与真实请求签名逐字一致（参数类型 + 返回类型）。"""
    real = parse_write_signatures(_read(_ADMIN_PATH))
    mock = parse_write_signatures(_read(_MOCK_PATH))
    assert set(real) == set(WRITE_ENDPOINT_NAMES), f"admin.ts 未解析到全部写接口：{sorted(real)}"
    assert mock == real, f"mock 与真实请求签名不一致：{mock} != {real}"


def test_admin_mock_contract_declares_write_endpoints(interfaces):
    """``AdminMockContract`` 必须声明这三个写接口，避免「契约只写在注释里」。"""
    fields = set(interfaces["AdminMockContract"].field_names)
    missing = set(WRITE_ENDPOINT_NAMES) - fields
    assert not missing, f"AdminMockContract 缺少写接口声明：{sorted(missing)}"


def test_no_random_data_in_admin_frontend():
    """禁止随机数据：假数据与 mock 必须是固定字面量。"""
    for path in (_ADMIN_PATH, _MOCK_PATH, _FIXTURES_PATH):
        source = _read(path)
        for banned in ("Math.random", "faker", "crypto.randomUUID", "Date.now()"):
            assert banned not in source, f"{path.name} 出现随机数据来源：{banned}"


def test_no_real_personal_info_in_fixtures():
    """禁止真实个人信息：账号一律 demo- 前缀，昵称一律「演示/示例」，不得出现邮箱。"""
    source = _read(_FIXTURES_PATH)
    usernames = re.findall(r"username:\s*'([^']*)'", source)
    assert usernames, "未解析到任何账号"
    for username in usernames:
        assert username.startswith("demo-"), f"账号 {username} 必须使用 demo- 前缀"
    display_names = re.findall(r"display_name:\s*'([^']*)'", source)
    for display_name in display_names:
        assert display_name.startswith(("演示", "示例")), f"昵称 {display_name} 必须使用演示/示例前缀"
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", source), "假数据中不得出现邮箱"


# --------------------------------------------------------------------------- A1 演示账号锁死


def _string_array(source: str, name: str) -> tuple[str, ...]:
    match = re.search(rf"{name}[^=]*=\s*(?:new Set\(\s*)?\[(.*?)\]", source, re.S)
    assert match is not None, f"未解析到 {name}"
    return tuple(re.findall(r"'([^']*)'", match.group(1)))


def test_demo_permission_catalog_matches_backend():
    """演示账号表的权限目录必须与后端 ``PERMISSIONS`` 完全一致（含顺序）。"""
    source = _strip_comments(_read(_DEMO_PATH))
    assert _string_array(source, "PERMISSION_CATALOG") == tuple(PERMISSIONS)


def test_demo_role_grants_match_backend():
    """角色授权必须与后端 ``permissions_of`` 逐项一致（admin 全量 / maintainer 子集 / employee 空）。"""
    source = _strip_comments(_read(_DEMO_PATH))
    catalog = _string_array(source, "PERMISSION_CATALOG")
    grants = set(_string_array(source, "MAINTAINER_GRANTS"))

    assert permissions_of(Role.ADMIN) == catalog
    assert permissions_of(Role.MAINTAINER) == tuple(item for item in catalog if item in grants)
    assert permissions_of(Role.EMPLOYEE) == ()


def test_demo_accounts_match_mock_fixtures_and_password_policy():
    """演示账号：角色合法、密码满足后端规则、落地页正确、账号集合与 mock 假数据一致。"""
    source = _strip_comments(_read(_DEMO_PATH))
    block = source[source.index("export const DEMO_ACCOUNTS") : source.index("export function findAccount")]
    usernames = re.findall(r"username: '([^']+)'", block)
    passwords = re.findall(r"password: '([^']+)'", block)
    roles = re.findall(r"role: '([^']+)'", block)
    entry_paths = re.findall(r"entryPath: '([^']+)'", block)

    assert len(usernames) == len(passwords) == len(roles) == len(entry_paths) >= 3
    assert {role for role in roles} == {item.value for item in Role}, "演示账号必须覆盖三种角色"

    for username, password, role, entry_path in zip(usernames, passwords, roles, entry_paths):
        assert username.startswith("demo-"), f"账号 {username} 必须使用 demo- 前缀"
        validate_password(password, username)  # 不合规直接抛 ValidationError
        assert entry_path == ("/admin" if role in {"admin", "maintainer"} else "/chat"), username

    fixture_users = set(re.findall(r"username: '([^']+)'", _read(_FIXTURES_PATH)))
    assert set(usernames) == fixture_users, "演示账号必须与 mock 假数据里的账号一一对应"


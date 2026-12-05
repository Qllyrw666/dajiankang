"""ops_console 权限策略（A1）：权限目录、角色策略、任务类型策略与密码规则。

冻结约束：
- 权限一律 ``resource:action`` 形式；:data:`PERMISSIONS` 是**唯一目录**
  （接口层 ``require(resource, action)``、前端 ``MeResponse.permissions``
  与 ``ADMIN_ROUTES`` 的 ``permission`` 都必须落在这个集合里）；
- :data:`ROLE_POLICY`：admin 全量；maintainer 只读 + graph_check / eval_offline +
  配置申请；employee 无任何后台权限；
- :data:`TASK_TYPE_POLICY`：maintainer **仅** ``graph_check`` / ``eval_offline``；
- 密码：≥10 位、含字母与数字、**不含用户名**；PBKDF2 迭代轮数 600000。

handler 不做权限判断，只调 ``require(resource, action)``；
策略只在这里定义，接口层与前端都不得各自再写一份。
"""

from __future__ import annotations

from contexts.ops_console.domain.enums import Role, TaskType
from contexts.ops_console.domain.errors import ValidationError

__all__ = [
    "PBKDF2_ITERATIONS",
    "PERMISSIONS",
    "ROLE_POLICY",
    "TASK_TYPE_POLICY",
    "can_run_task",
    "permissions_of",
    "validate_password",
]

#: PBKDF2-HMAC-SHA256 迭代轮数（入库到 ``ops_users.pwd_iterations``，便于将来升级）。
PBKDF2_ITERATIONS = 600_000

#: 权限目录（唯一真源）。
PERMISSIONS: tuple[str, ...] = (
    "overview:read",
    "runtime:read",
    "health:read",
    "health:probe",
    "metrics:read",
    "versions:read",
    "graph:read",
    "graph:check",
    "documents:read",
    "documents:register",
    "documents:ingest",
    "documents:reindex",
    "tasks:read",
    "tasks:cancel",
    "config:read",
    "config:request",
    "config:write",
    "cache:clear",
    "errors:read",
    "capabilities:read",
    "prompts:read",
    "eval:run",
    "eval:read",
    "users:read",
    "users:write",
    "tokens:read",
    "tokens:write",
)

#: maintainer 的权限：只读观测 + 图谱校验 + 离线评测 + 配置申请；
#: **不含** documents:ingest / documents:reindex / config:write / cache:clear / users:* / tokens:*。
_MAINTAINER_PERMISSIONS: tuple[str, ...] = (
    "overview:read",
    "runtime:read",
    "health:read",
    "health:probe",
    "metrics:read",
    "versions:read",
    "graph:read",
    "graph:check",
    "documents:read",
    "tasks:read",
    "config:read",
    "config:request",
    "errors:read",
    "capabilities:read",
    "prompts:read",
    "eval:run",
    "eval:read",
)

#: 角色 → 权限集合。
ROLE_POLICY: dict[Role, frozenset[str]] = {
    Role.ADMIN: frozenset(PERMISSIONS),
    Role.MAINTAINER: frozenset(_MAINTAINER_PERMISSIONS),
    Role.EMPLOYEE: frozenset(),
}

#: 角色 → 允许发起的任务类型。
TASK_TYPE_POLICY: dict[Role, frozenset[TaskType]] = {
    Role.ADMIN: frozenset(
        {TaskType.INGEST, TaskType.REINDEX, TaskType.EVAL_OFFLINE, TaskType.GRAPH_CHECK}
    ),
    Role.MAINTAINER: frozenset({TaskType.GRAPH_CHECK, TaskType.EVAL_OFFLINE}),
    Role.EMPLOYEE: frozenset(),
}

#: 密码最小长度。
PASSWORD_MIN_LENGTH = 10


def permissions_of(role: Role) -> tuple[str, ...]:
    """角色的权限（按 :data:`PERMISSIONS` 顺序输出，便于前端稳定展示）。"""
    granted = ROLE_POLICY.get(role, frozenset())
    return tuple(item for item in PERMISSIONS if item in granted)


def can_run_task(role: Role, task_type: TaskType) -> bool:
    """角色是否允许发起该类型任务。"""
    return task_type in TASK_TYPE_POLICY.get(role, frozenset())


def validate_password(password: str, username: str) -> None:
    """密码规则：≥10 位、含字母与数字、不含用户名；不合规抛 ``ValidationError``。"""
    if not isinstance(password, str) or len(password) < PASSWORD_MIN_LENGTH:
        raise ValidationError("密码至少 10 位。")
    if not any(char.isalpha() for char in password):
        raise ValidationError("密码必须包含字母。")
    if not any(char.isdigit() for char in password):
        raise ValidationError("密码必须包含数字。")
    if username and username.lower() in password.lower():
        raise ValidationError("密码不得包含用户名。")

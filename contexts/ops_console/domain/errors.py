"""ops_console 领域错误（A0 骨架）。

约束：对外只暴露「可归因类别」，不含堆栈、异常文本、模块名、密钥；
接口层在 A1 把它们映射到共享契约
``contexts.medical_qa.interfaces.schemas.ErrorCode`` 的
``UNAUTHORIZED`` / ``FORBIDDEN`` / ``CONFLICT`` / ``INVALID_REQUEST`` 等码。
"""

from __future__ import annotations

__all__ = [
    "AuthenticationRequired",
    "ConflictError",
    "NotFoundError",
    "OpsError",
    "PermissionDenied",
    "ValidationError",
]


class OpsError(Exception):
    """运维控制台领域错误基类（对外只暴露类别，不暴露内部细节）。"""


class AuthenticationRequired(OpsError):
    """未认证：缺凭证 / 凭证无效 / 会话已吊销或过期。"""


class PermissionDenied(OpsError):
    """已认证但无权限（含 CSRF 校验失败）。"""


class ConflictError(OpsError):
    """与当前状态冲突：幂等重放、破坏性阶段取消、任务已在运行等。"""


class NotFoundError(OpsError):
    """目标资源不存在。"""


class ValidationError(OpsError):
    """入参不合法：白名单外 key、路径越界、文件类型 / 大小不符等。"""

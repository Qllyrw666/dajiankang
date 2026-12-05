"""创建**唯一**引导管理员（A1）。

用法：

    # 环境变量（CI / 容器）
    OPS_ADMIN_USERNAME=admin OPS_ADMIN_PASSWORD='至少10位含字母数字' py -3.12 scripts/init_admin.py

    # 交互输入（密码经 getpass，不回显、不落日志）
    py -3.12 scripts/init_admin.py

约束：
- 只创建**一个**引导 admin：已存在任何 admin 账号时拒绝（退出码 1），绝不覆盖、不改密；
- 密码规则：≥10 位、含字母与数字、不含用户名（``domain.policy.validate_password``）；
- ``must_change_password=1`` → 首登强制改密；
- 密码只经 env / stdin 传入，**不写日志、不写审计、不写库**（库里只存 PBKDF2 派生值 + salt）；
- 账号创建与审计在同一事务（``with_tx()``）。
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.logging_config import get_logger  # noqa: E402
from config.settings import load_settings  # noqa: E402
from contexts.ops_console.application.audit_service import AuditService  # noqa: E402
from contexts.ops_console.composition import build_ops_context  # noqa: E402
from contexts.ops_console.domain.clock import now_iso  # noqa: E402
from contexts.ops_console.domain.enums import Role  # noqa: E402
from contexts.ops_console.domain.errors import ValidationError  # noqa: E402
from contexts.ops_console.domain.policy import PBKDF2_ITERATIONS, validate_password  # noqa: E402
from contexts.ops_console.infrastructure.audit_log import SqliteAuditLog  # noqa: E402
from contexts.ops_console.infrastructure.passwords import Pbkdf2PasswordHasher  # noqa: E402
from contexts.ops_console.infrastructure.unit_of_work import OpsUnitOfWork  # noqa: E402

logger = get_logger(__name__)

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_INVALID = 2


def _read_credentials() -> tuple[str, str]:
    username = (os.environ.get("OPS_ADMIN_USERNAME") or "").strip()
    password = os.environ.get("OPS_ADMIN_PASSWORD") or ""
    if not username:
        username = input("引导管理员用户名: ").strip()
    if not password:
        password = getpass.getpass("引导管理员密码（≥10 位，含字母与数字）: ")
        confirm = getpass.getpass("再输入一次确认: ")
        if password != confirm:
            raise ValidationError("两次输入的密码不一致。")
    if not username:
        raise ValidationError("用户名不能为空。")
    return username, password


def _has_admin(users: Any) -> bool:
    return int(users.count_by_role(Role.ADMIN.value)) > 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="创建唯一引导管理员")
    parser.add_argument("--db", dest="db_path", default=None, help="运维库路径（默认 Settings.ops_db_path）")
    args = parser.parse_args(argv)

    settings = load_settings()
    context = build_ops_context(settings=settings, db_path=args.db_path)
    audit = AuditService(SqliteAuditLog(context.db))
    uow = OpsUnitOfWork(context.db)
    hasher = Pbkdf2PasswordHasher()

    try:
        username, password = _read_credentials()
        validate_password(password, username)
    except ValidationError as exc:
        print(f"密码不合规：{exc}", file=sys.stderr)
        return EXIT_INVALID

    if _has_admin(context.users):
        print("已存在管理员账号，拒绝创建第二个引导管理员。", file=sys.stderr)
        return EXIT_REFUSED
    if context.users.get_by_username(username) is not None:
        print("用户名已存在，拒绝覆盖。", file=sys.stderr)
        return EXIT_REFUSED

    password_hash, password_salt = hasher.hash(password, iterations=PBKDF2_ITERATIONS)
    created_at = now_iso()

    def _tx(tx: Any) -> int:
        user_id = context.users.create(
            tx,
            username=username,
            display_name="引导管理员",
            role=Role.ADMIN.value,
            password_hash=password_hash,
            password_salt=password_salt,
            pwd_iterations=PBKDF2_ITERATIONS,
            must_change_password=True,
            created_at=created_at,
            created_by="bootstrap",
        )
        audit.record(
            tx,
            {
                "ts": created_at,
                "actor_id": None,
                "actor_username": "bootstrap",
                "auth_method": "anonymous",
                "action": "users.bootstrap",
                "resource": "users",
                "target": username,
                "before": None,
                "after": {"user_id": user_id, "role": Role.ADMIN.value,
                          "pwd_iterations": PBKDF2_ITERATIONS, "must_change_password": True},
                "reason": "引导管理员创建",
                "ip": None,
                "ua": None,
                "request_id": None,
                "result": "ok",
                "role": None,
            },
        )
        return user_id

    user_id = uow.run(_tx)
    print(f"已创建引导管理员：{username}（id={user_id}），首次登录必须修改密码。")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())

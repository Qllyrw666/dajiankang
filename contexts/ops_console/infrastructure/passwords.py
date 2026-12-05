"""密码派生（``PasswordHasherPort`` 实现）：PBKDF2-HMAC-SHA256。

- 每用户独立 salt（16 字节随机），迭代轮数入库（``ops_users.pwd_iterations``）；
- 校验用 ``hmac.compare_digest`` 做常量时间比对；
- 明文密码**只在本模块的入参里出现**，不写日志、不写库、不进审计。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

__all__ = ["Pbkdf2PasswordHasher"]

_SALT_BYTES = 16
_DKLEN = 32


class Pbkdf2PasswordHasher:
    """PBKDF2-HMAC-SHA256 派生器。"""

    def hash(self, password: str, *, iterations: int) -> tuple[str, str]:
        """返回 ``(password_hash, salt)``，两者均为 base64 字符串。"""
        if iterations < 1:
            raise ValueError("iterations 必须为正整数")
        salt = secrets.token_bytes(_SALT_BYTES)
        derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations, dklen=_DKLEN)
        return (
            base64.b64encode(derived).decode("ascii"),
            base64.b64encode(salt).decode("ascii"),
        )

    def verify(self, password: str, *, password_hash: str, salt: str, iterations: int) -> bool:
        """常量时间比对；任何解码异常都按「不匹配」处理（不抛内部细节）。"""
        try:
            salt_bytes = base64.b64decode(salt.encode("ascii"), validate=True)
            expected = base64.b64decode(password_hash.encode("ascii"), validate=True)
        except Exception:
            return False
        if iterations < 1:
            return False
        derived = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt_bytes, iterations, dklen=len(expected)
        )
        return hmac.compare_digest(derived, expected)

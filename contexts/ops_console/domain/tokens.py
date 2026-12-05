"""API 令牌（Bearer）的取值与摘要规则（领域层，application 与 infrastructure 共用）。

- 明文格式：``xlk_`` + 32 字节随机（``secrets.token_urlsafe(32)``）；
- 库内**只存 sha256**（``ops_api_tokens.token_sha256``）；
- 明文只在创建响应里返回一次，任何日志 / 审计 / 列表接口都不得出现。
"""

from __future__ import annotations

import hashlib
import secrets

__all__ = ["TOKEN_PREFIX", "generate_token", "hash_token"]

#: 令牌明文前缀（``resolve_identity`` 据此判定 Bearer 形态）
TOKEN_PREFIX = "xlk_"


def generate_token() -> str:
    """生成一个新的令牌明文（32 字节随机）。"""
    return f"{TOKEN_PREFIX}{secrets.token_urlsafe(32)}"


def hash_token(token: str) -> str:
    """令牌明文 → 库内存储值（sha256 hex）。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()

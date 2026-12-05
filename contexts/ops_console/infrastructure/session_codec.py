"""会话令牌编解码（``SessionCodecPort`` 实现）：``{jti, uid, role, exp}`` + HMAC-SHA256。

令牌格式：``v1.<payload_b64url>.<sig_b64url>``
- payload 是 JSON：``{"jti": ..., "uid": ..., "role": ..., "exp": "<UTC ISO8601 ms Z>"}``；
- 签名是 ``HMAC-SHA256(secret, payload_b64url)``；
- **权威性在库**（``ops_sessions``）：签名只保证「Cookie 没被篡改」，
  吊销 / 过期 / 账号停用一律以库为准（见 ``application/auth_service.py``）。

密钥：``Settings.ops_session_secret``；留空时 dev/test 用**进程内随机值**
（重启即所有会话失效），``app_env=prod`` 留空直接抛错。密钥**永不**进日志。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from typing import Any, Mapping

from config.logging_config import get_logger
from config.settings import Settings

from contexts.ops_console.domain.clock import parse_iso, now_utc

logger = get_logger(__name__)

__all__ = ["HmacSessionCodec", "resolve_session_secret"]

_VERSION = "v1"
_PROCESS_SECRET: str | None = None


def resolve_session_secret(settings: Settings) -> str:
    """取会话签名密钥；prod 缺密钥直接失败，dev/test 回落进程内随机值。"""
    global _PROCESS_SECRET
    raw = settings.ops_session_secret
    value = raw.get_secret_value() if hasattr(raw, "get_secret_value") else str(raw or "")
    if value:
        return value
    if settings.app_env == "prod":
        raise RuntimeError("app_env=prod 必须配置 OPS_SESSION_SECRET")
    if _PROCESS_SECRET is None:
        _PROCESS_SECRET = secrets.token_hex(32)
        logger.warning("未配置 OPS_SESSION_SECRET：使用进程内随机密钥，重启后会话全部失效")
    return _PROCESS_SECRET


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + padding).encode("ascii"))


class HmacSessionCodec:
    """HMAC-SHA256 会话令牌编解码。"""

    def __init__(self, secret: str) -> None:
        if not secret:
            raise ValueError("会话密钥不能为空")
        self._secret = secret.encode("utf-8")

    def _sign(self, payload_b64: str) -> str:
        digest = hmac.new(self._secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
        return _b64encode(digest)

    def issue(self, *, jti: str, user_id: int, role: str, expires_at: str) -> str:
        payload = {"jti": jti, "uid": int(user_id), "role": role, "exp": expires_at}
        payload_b64 = _b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        return f"{_VERSION}.{payload_b64}.{self._sign(payload_b64)}"

    def verify(self, token: str) -> Mapping[str, Any] | None:
        """校验签名与 ``exp``；任何异常都返回 None（不抛内部细节）。"""
        try:
            version, payload_b64, signature = token.split(".")
        except (ValueError, AttributeError):
            return None
        if version != _VERSION:
            return None
        expected = self._sign(payload_b64)
        if not hmac.compare_digest(expected, signature):
            return None
        try:
            payload = json.loads(_b64decode(payload_b64).decode("utf-8"))
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        if not {"jti", "uid", "role", "exp"} <= set(payload):
            return None
        try:
            if parse_iso(str(payload["exp"])) <= now_utc():
                return None
        except Exception:
            return None
        return payload

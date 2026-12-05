"""预检确认令牌（A3，强制）。

``preflight`` 签发、``ingest`` 校验，绑定 ``doc_ids + mode + operator``，
有效期 10 分钟、一次性（重放 → 409）。令牌只含哈希摘要，不含路径与文件内容。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
import time
import uuid
from typing import Any, Iterable

from contexts.ops_console.domain.errors import ConflictError

__all__ = ["ConfirmTokenCodec", "CONFIRM_TTL_SECONDS"]

#: 令牌有效期（秒）
CONFIRM_TTL_SECONDS = 600


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


class ConfirmTokenCodec:
    """HMAC 签名的确认令牌（进程内一次性）。"""

    def __init__(self, secret: str, *, ttl_seconds: int = CONFIRM_TTL_SECONDS) -> None:
        if not secret:
            # 无密钥时退化为进程随机密钥：重启后旧令牌自然失效（符合预期）
            secret = uuid.uuid4().hex
        self._secret = secret.encode("utf-8")
        self._ttl = int(ttl_seconds)
        self._used: set[str] = set()
        self._lock = threading.Lock()

    @staticmethod
    def _params_hash(doc_ids: Iterable[str], mode: str) -> str:
        payload = json.dumps(
            {"doc_ids": sorted(str(item) for item in doc_ids), "mode": mode},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _sign(self, body: str) -> str:
        return _b64(hmac.new(self._secret, body.encode("ascii"), hashlib.sha256).digest())

    def issue(self, *, doc_ids: Iterable[str], mode: str, user_id: int | None) -> tuple[str, str]:
        """返回 ``(token, expires_at)``。"""
        payload = {
            "p": self._params_hash(doc_ids, mode),
            "u": user_id,
            "j": uuid.uuid4().hex,
            "e": int(time.time()) + self._ttl,
        }
        body = _b64(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        expires_at = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(payload["e"])) + ".000Z"
        return f"{body}.{self._sign(body)}", expires_at

    def verify(self, token: str, *, doc_ids: Iterable[str], mode: str, user_id: int | None) -> None:
        """校验失败一律 409（不区分「过期/伪造/参数不符」，避免探测）。"""
        try:
            body, signature = str(token).split(".", 1)
            if not hmac.compare_digest(self._sign(body), signature):
                raise ValueError("bad signature")
            payload: dict[str, Any] = json.loads(_unb64(body))
            if int(payload.get("e", 0)) < int(time.time()):
                raise ValueError("expired")
            if payload.get("p") != self._params_hash(doc_ids, mode):
                raise ValueError("params mismatch")
            if user_id is not None and payload.get("u") not in (None, user_id):
                raise ValueError("operator mismatch")
            jti = str(payload.get("j") or "")
            with self._lock:
                if jti in self._used:
                    raise ValueError("replayed")
                self._used.add(jti)
                if len(self._used) > 4096:  # 简单上限，避免无界增长
                    self._used.clear()
        except ConflictError:
            raise
        except Exception:
            raise ConflictError("预检确认令牌无效或已过期，请重新预检。") from None

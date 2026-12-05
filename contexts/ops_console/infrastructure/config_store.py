"""配置快照与覆盖层存储（A4）。

- 覆盖层位置：``runtime/config_override.json``（**不写 config/**，避免被提交）；
- 只允许 ``CONFIG_OVERRIDE_WHITELIST`` 的 5 个 key；
- 写覆盖层由「配置申请回填」触发：``applied_at`` 为空时**不得**落盘；
- 敏感值一律脱敏（``Settings.masked_dump()``），永不回显明文。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from config.settings import CONFIG_OVERRIDE_WHITELIST

from contexts.ops_console.domain.clock import now_iso
from contexts.ops_console.domain.errors import NotFoundError, ValidationError

__all__ = ["ConfigStore"]

#: 可写白名单（唯一真源在 config.settings）
WRITABLE_KEYS: tuple[str, ...] = tuple(CONFIG_OVERRIDE_WHITELIST)


class ConfigStore:
    """配置快照 / 覆盖层 / 变更申请。"""

    def __init__(self, *, settings: Any, db: Any) -> None:
        self._settings = settings
        self._db = db
        self._path = Path(getattr(settings, "config_override_path", "runtime/config_override.json"))

    # ------------------------------------------------------------------ 覆盖层

    def overrides(self) -> dict[str, Any]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def write_override(self, values: Mapping[str, Any]) -> None:
        invalid = [key for key in values if key not in WRITABLE_KEYS]
        if invalid:
            raise ValidationError(f"配置项不在白名单内：{', '.join(sorted(invalid))}")
        merged = dict(self.overrides())
        merged.update({key: values[key] for key in values})
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self._path)

    # ------------------------------------------------------------------ 快照

    def snapshot(self) -> dict[str, Any]:
        overrides = self.overrides()
        items: list[dict[str, Any]] = []
        for key in WRITABLE_KEYS:
            base = getattr(self._settings, key, None)
            items.append(
                {
                    "key": key,
                    "current": base,
                    "override": overrides.get(key),
                    "editable": True,
                    "requires_restart": True,
                    "source": "override" if key in overrides else "env",
                }
            )
        # 只读的关键参数（只展示、不可改，避免「改了没生效」的错觉）
        for key in ("answer_max_chars", "llm_max_tokens", "evidence_char_budget", "app_env"):
            items.append(
                {
                    "key": key,
                    "current": getattr(self._settings, key, None),
                    "override": None,
                    "editable": False,
                    "requires_restart": True,
                    "source": "env",
                }
            )
        masked: dict[str, str] = {}
        dump = getattr(self._settings, "masked_dump", None)
        if callable(dump):
            try:
                masked = {str(k): str(v) for k, v in (dump() or {}).items()}
            except Exception:
                masked = {}
        return {
            "items": items,
            "masked": masked,
            "override_path": str(self._path),
            "override_exists": self._path.exists(),
            "config_write_enabled": bool(getattr(self._settings, "config_write_enabled", False)),
        }

    # ------------------------------------------------------------------ 变更申请

    def create_request(
        self, *, key: str, requested_value: str, reason: str, requested_by: int | None,
        request_id: str | None,
    ) -> dict[str, Any]:
        if key not in WRITABLE_KEYS:
            raise ValidationError(f"配置项不在白名单内：{key}")
        current = getattr(self._settings, key, None)
        ts = now_iso()
        with self._db.with_tx() as conn:
            cur = conn.execute(
                "INSERT INTO ops_config_requests (key, current_value, requested_value, reason, "
                "requested_by, requested_at, status, request_id) VALUES (?, ?, ?, ?, ?, ?, 'requested', ?)",
                (key, str(current), str(requested_value), reason, requested_by, ts, request_id),
            )
            return {
                "id": int(cur.lastrowid or 0),
                "key": key,
                "status": "requested",
                "requested_at": ts,
            }

    def list_requests(self, *, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._db.connection().execute(
            "SELECT * FROM ops_config_requests ORDER BY requested_at DESC, id DESC LIMIT ?",
            (max(1, min(limit, 500)),),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_request(self, request_id: int) -> dict[str, Any]:
        row = self._db.connection().execute(
            "SELECT * FROM ops_config_requests WHERE id = ?", (int(request_id),)
        ).fetchone()
        if row is None:
            raise NotFoundError("配置申请不存在。")
        return dict(row)

    def apply_request(self, request_id: int, *, applied_by: int | None, note: str) -> dict[str, Any]:
        """回填「已执行」：此时才写覆盖层（未回填不得落盘）。"""
        row = self.get_request(request_id)
        if row.get("applied_at"):
            return {
                "id": int(row["id"]),
                "status": "applied",
                "applied_at": str(row["applied_at"]),
                "override_written": False,
            }
        value = _coerce(row["key"], str(row.get("requested_value")))
        self.write_override({str(row["key"]): value})
        ts = now_iso()
        with self._db.with_tx() as conn:
            conn.execute(
                "UPDATE ops_config_requests SET applied_at = ?, applied_by = ?, status = 'applied', "
                "applied_note = ? WHERE id = ?",
                (ts, applied_by, note, int(request_id)),
            )
        return {"id": int(request_id), "status": "applied", "applied_at": ts, "override_written": True}


def _coerce(key: str, raw: str) -> Any:
    """按基类型转换（bool/int/float），失败即 400。"""
    base = None
    from config.settings import Settings

    field = getattr(Settings, "model_fields", {}).get(key)
    base = getattr(field, "annotation", None)
    text = raw.strip()
    if text.lower() in {"true", "false"} and str(base).endswith("bool"):
        return text.lower() == "true"
    try:
        if str(base).endswith("int"):
            return int(float(text))
        if str(base).endswith("float"):
            return float(text)
    except ValueError:
        raise ValidationError(f"配置项 {key} 需要数值。") from None
    return raw

"""A3 知识维护（只读）+ 漂移自检任务。

**只读底线（13.2）**：本服务不提供任何图谱写入方法；「维护」= schema 查看、
关系目录、模板预览、实体抽样、漂移自检。真正的知识扩充路径是「医学资料入库」。
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from contexts.ops_console.domain.enums import TaskType
from contexts.ops_console.domain.errors import ValidationError

__all__ = ["KnowledgeService"]


class KnowledgeService:
    """知识只读视图 + ``graph_check`` 任务。"""

    def __init__(
        self,
        *,
        catalog: Mapping[str, Any],
        schema_probe: Callable[[], Mapping[str, Any]] | None,
        preview: Callable[[str, str, int], Mapping[str, Any]] | None,
        check: Callable[[], Mapping[str, Any]] | None,
        tasks: Any,
    ) -> None:
        self._catalog = dict(catalog)
        self._schema_probe = schema_probe
        self._preview = preview
        self._check = check
        self._tasks = tasks

    # ------------------------------------------------------------------ 关系 / schema

    def _relations(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for key, spec in self._catalog.items():
            quality = str(getattr(spec, "quality", "ok"))
            available = quality == "ok"
            rows.append(
                {
                    "name": key,
                    "label": str(getattr(spec, "label", key)),
                    "available": available,
                    "gap_note": None if available else "图谱暂无该关系数据（数据缺口），预览为空",
                }
            )
        return rows

    def schema(self) -> dict[str, Any]:
        labels: set[str] = set()
        for spec in self._catalog.values():
            labels.add(str(getattr(spec, "from_label", "")))
            labels.add(str(getattr(spec, "to_label", "")))
        if self._schema_probe is not None:
            try:
                probed = self._schema_probe() or {}
                labels.update(str(item) for item in probed.get("node_labels") or [])
            except Exception:
                pass  # 实测失败退回目录推导，页面不空转
        return {
            "node_labels": sorted(label for label in labels if label),
            "relations": self._relations(),
        }

    # ------------------------------------------------------------------ 预览 / 抽样

    def preview(self, query_type: str, subject: str, *, limit: int = 10) -> dict[str, Any]:
        if not query_type:
            raise ValidationError("query_type 不能为空。")
        rows: list[dict[str, Any]] = []
        truncated = False
        if self._preview is not None:
            try:
                payload = self._preview(query_type, subject, max(1, min(limit, 20))) or {}
                rows = list(payload.get("rows") or [])
                truncated = bool(payload.get("truncated", False))
            except Exception:
                rows = []
        return {"query_type": query_type, "subject": subject, "rows": rows, "truncated": truncated}

    def sample(self, intent: str) -> dict[str, Any]:
        payload = self.preview(intent, "", limit=5) if intent else {
            "rows": [], "truncated": False, "query_type": intent
        }
        return {
            "intent": intent,
            "question": f"（抽样）与「{intent}」相关的典型问题",
            "rows": payload["rows"],
        }

    # ------------------------------------------------------------------ 漂移自检

    def start_check(self, *, actor: Mapping[str, Any], request_id: str | None) -> dict[str, Any]:
        def _run(handle: Any) -> dict[str, Any]:
            handle.checkpoint("parsed")
            if self._check is None:
                return {"report": {"checked": 0, "drift": []}}
            report = dict(self._check() or {})
            handle.progress(90)
            return {"report": report}

        return self._tasks.create(
            task_type=TaskType.GRAPH_CHECK,
            params={"scope": "relation_catalog"},
            actor=actor,
            request_id=request_id,
            run=_run,
            reason="关系目录漂移自检（只读）",
        )

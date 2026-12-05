"""A6 能力清单 / prompt 指纹 / 离线评测 / 版本工具。

- 能力清单：22 类意图 + 10 条关系目录 + 能力开关 + 缺口说明（只读）；
- prompt：只给 sha256 与长度，**不回传全文**；
- 离线评测：在 ``job`` 车道执行，不与入库抢 worker；报告只读 ``eval/reports`` 白名单目录。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Callable, Mapping

from contexts.ops_console.domain.clock import now_iso
from contexts.ops_console.domain.enums import TaskType

__all__ = ["CapabilityService"]


class CapabilityService:
    """能力与评测用例。"""

    def __init__(
        self,
        *,
        settings: Any,
        knowledge: Any,
        tasks: Any,
        eval_runner: Callable[[str, int | None], Mapping[str, Any]] | None = None,
        prompts: Mapping[str, str] | None = None,
        reports_dir: Path | None = None,
    ) -> None:
        self._settings = settings
        self._knowledge = knowledge
        self._tasks = tasks
        self._eval_runner = eval_runner
        self._prompts = dict(prompts or {})
        self._reports_dir = Path(reports_dir or (Path(getattr(settings, "eval_dir", "eval")) / "reports"))

    # ------------------------------------------------------------------ 能力

    def capabilities(self) -> dict[str, Any]:
        from contexts.medical_qa.domain.enums import QUERY_TYPE_LABELS

        relations = self._knowledge.schema()["relations"]
        intents = [
            {"value": str(query_type.value), "label": str(label)}
            for query_type, label in QUERY_TYPE_LABELS.items()
        ]
        gaps = [
            f"{item['name']}：{item['gap_note']}"
            for item in relations
            if not item["available"] and item.get("gap_note")
        ]
        switches = {
            "enable_subgraph": bool(getattr(self._settings, "enable_subgraph", False)),
            "enable_doc_multi_query": bool(getattr(self._settings, "enable_doc_multi_query", False)),
            "warmup_on_startup": bool(getattr(self._settings, "warmup_on_startup", False)),
        }
        return {"intents": intents, "relations": relations, "switches": switches, "gaps": gaps}

    def prompt_fingerprints(self) -> dict[str, Any]:
        rows = []
        for name, text in sorted(self._prompts.items()):
            content = str(text)
            rows.append(
                {
                    "name": name,
                    "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                    "length": len(content),
                }
            )
        return {"prompts": rows}

    # ------------------------------------------------------------------ 评测

    def start_eval(self, *, suite: str, limit: int | None, actor: Mapping[str, Any], request_id: str | None) -> dict[str, Any]:
        def _run(handle: Any) -> dict[str, Any]:
            handle.checkpoint("parsed")
            if self._eval_runner is None:
                return {"report": {"skipped": True, "reason": "评测运行器未装配"}}
            result = dict(self._eval_runner(suite, limit) or {})
            handle.progress(90)
            return {"report": result}

        return self._tasks.create(
            task_type=TaskType.EVAL_OFFLINE,
            params={"suite": suite, "limit": limit},
            actor=actor,
            request_id=request_id,
            run=_run,
            reason=f"离线评测：{suite}",
        )

    def reports(self) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        if self._reports_dir.is_dir():
            for path in sorted(self._reports_dir.glob("*"), key=lambda item: item.stat().st_mtime, reverse=True)[:100]:
                if not path.is_file():
                    continue
                stat = path.stat()
                rows.append(
                    {
                        "file": path.name,
                        "created_at": now_iso() if not stat.st_mtime else _iso(stat.st_mtime),
                        "size_bytes": int(stat.st_size),
                    }
                )
        return {"reports": rows}


def _iso(timestamp: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

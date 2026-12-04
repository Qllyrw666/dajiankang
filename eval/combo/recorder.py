"""录制 / 回放（W1）：真机跑一次，离线反复重判。

动因：R 层（真机直连）每次跑都要真 LLM + 真图谱，改一条 rubric 就重跑一遍模型，
既慢又不可复现。因此把「模型与检索说了什么」录成 jsonl，把「怎么判」交给离线。

约定：
- 录制文件头部写 ``rubric_stamp()``；**跨版本不得比较通过率**；
- 录制内容只放对外可观测字段（``Answer.to_public_dict`` + 证据摘要 + 白名单 trace），
  不含密钥、原始 Cypher、堆栈；
- 回放不重新调用任何端口。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from eval.combo.rubric import RUBRIC_VERSION, rubric_stamp

__all__ = ["TurnRecord", "Recorder", "load_records"]

#: 会话里允许落盘的白名单键（与 trace 白名单保持一致）
_TRACE_KEYS = ("query_type", "internal_flags", "evidence_facets", "new_subject", "bare_new_subject")


@dataclass
class TurnRecord:
    """一轮的完整可观测结果。"""

    case_id: str
    turn_index: int
    question: str
    session_id: str | None = None
    answer: dict[str, Any] = field(default_factory=dict)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    trace: dict[str, Any] = field(default_factory=dict)
    elapsed_ms: float = 0.0
    error: str = ""

    @classmethod
    def from_answer(
        cls,
        *,
        case_id: str,
        turn_index: int,
        question: str,
        session_id: str | None,
        answer: object,
        evidence: Iterable[object] = (),
        trace: dict[str, Any] | None = None,
        elapsed_ms: float = 0.0,
        error: str = "",
    ) -> "TurnRecord":
        public = answer.to_public_dict() if hasattr(answer, "to_public_dict") else {}
        items = [
            {
                "content": str(getattr(item, "content", "")),
                "source_type": str(getattr(getattr(item, "source_type", ""), "value", "")),
                "locator": str(getattr(item, "locator", "")),
                "score": float(getattr(item, "score", 0.0) or 0.0),
                "metadata": dict(getattr(item, "metadata", {}) or {}),
            }
            for item in evidence
        ]
        safe_trace = {k: v for k, v in dict(trace or {}).items() if k in _TRACE_KEYS}
        return cls(
            case_id=str(case_id),
            turn_index=int(turn_index),
            question=str(question),
            session_id=session_id,
            answer=public,
            evidence=items,
            trace=safe_trace,
            elapsed_ms=float(elapsed_ms),
            error=str(error),
        )


class Recorder:
    """写 jsonl；头部一行是版本戳，读的时候先校验版本。"""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def save(self, records: Iterable[TurnRecord]) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        header = {
            "_header": True,
            **rubric_stamp(),
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "record_count": 0,
        }
        rows = [asdict(record) for record in records]
        header["record_count"] = len(rows)
        self.path.write_text(
            "\n".join(json.dumps(row, ensure_ascii=False) for row in [header, *rows]) + "\n",
            encoding="utf-8",
        )
        return self.path


def load_records(path: Path | str) -> tuple[dict[str, Any], list[TurnRecord]]:
    """返回 (头部, 记录列表)；头部缺失或版本不一致时**显式报错**，不静默降级。"""
    text = Path(path).read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise ValueError("录制文件为空")
    header = json.loads(lines[0])
    if not header.get("_header"):
        raise ValueError("录制文件缺少头部（无法确认 rubric 版本）")
    if int(header.get("rubric_version", -1)) != RUBRIC_VERSION:
        raise ValueError(
            f"rubric 版本不一致：录制 {header.get('rubric_version')}，当前 {RUBRIC_VERSION}；"
            "跨版本比较通过率无效"
        )
    records = [TurnRecord(**json.loads(line)) for line in lines[1:]]
    if header.get("record_count") not in (None, len(records)):
        raise ValueError("record_count 与记录数不一致，录制可能被截断")
    return header, records

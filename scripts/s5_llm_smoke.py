"""S5 真实 DeepSeek 冒烟（手动执行，不纳入 pytest 全量回归）。

用户确认：S5 只允许 **1~2 次真实 LLM 调用**（回答生成 + 意图兜底各一）。
本脚本是唯一产生真实 LLM 调用的入口，默认不会被 pytest 收集，避免每次回归都产生费用。

用法：
    py -3.12 scripts/s5_llm_smoke.py
    py -3.12 scripts/s5_llm_smoke.py --out <结果json路径>

输出：两次调用的耗时、返回文本（截断）、成功标记；不含 API Key 与请求头。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.settings import get_settings  # noqa: E402
from contexts.medical_qa.application.answer_generator import (  # noqa: E402
    GroundedAnswerGenerator,
)
from contexts.medical_qa.domain.enums import EntityType, QueryType, SourceType  # noqa: E402
from contexts.medical_qa.domain.value_objects import (  # noqa: E402
    Evidence,
    EvidenceBundle,
    HealthEntity,
    Intent,
    Question,
)
from contexts.medical_qa.infrastructure.llm import OpenAILlmAdapter  # noqa: E402
from contexts.medical_qa.infrastructure.llm_intent import LlmIntentRecognizer  # noqa: E402

_QUESTION = "难产有哪些症状"
_EVIDENCE = "难产的常见症状包括宫缩乏力、产程延长与胎心异常。"
_MAX_PREVIEW = 120


def _preview(text: str) -> str:
    flat = " ".join(str(text or "").split())
    return flat[:_MAX_PREVIEW] + ("…" if len(flat) > _MAX_PREVIEW else "")


def run() -> dict:
    settings = get_settings()
    if not settings.llm_api_key.get_secret_value():
        return {"error": "LLM_API_KEY 未配置，跳过真实冒烟"}

    llm = OpenAILlmAdapter(settings=settings)
    report: dict = {"model": settings.llm_model, "calls": []}

    # --- 调用 1：有依据的中文回答生成 ---
    bundle = EvidenceBundle()
    bundle.add(Evidence(_EVIDENCE, SourceType.KNOWLEDGE_GRAPH, "知识图谱/Disease"))
    intent = Intent(
        query_type=QueryType.DISEASE_SYMPTOMS,
        subject=HealthEntity("难产", EntityType.DISEASE),
    )
    started = time.perf_counter()
    try:
        text = GroundedAnswerGenerator(llm).generate(_QUESTION, intent, bundle)
        report["calls"].append({
            "purpose": "回答生成", "ok": True,
            "elapsed_seconds": round(time.perf_counter() - started, 3),
            "preview": _preview(text),
        })
    except Exception as exc:
        report["calls"].append({
            "purpose": "回答生成", "ok": False,
            "elapsed_seconds": round(time.perf_counter() - started, 3),
            "error_type": type(exc).__name__,
        })

    # --- 调用 2：LLM 意图兜底 ---
    started = time.perf_counter()
    try:
        recognized = LlmIntentRecognizer(llm).recognize(Question.of("难产不能吃什么"))
        report["calls"].append({
            "purpose": "意图兜底", "ok": recognized is not None,
            "elapsed_seconds": round(time.perf_counter() - started, 3),
            "query_type": recognized.query_type.value if recognized else None,
            "entity": recognized.subject.name if recognized else None,
        })
    except Exception as exc:
        report["calls"].append({
            "purpose": "意图兜底", "ok": False,
            "elapsed_seconds": round(time.perf_counter() - started, 3),
            "error_type": type(exc).__name__,
        })

    report["total_real_llm_calls"] = len(report["calls"])
    report["all_ok"] = all(c["ok"] for c in report["calls"])
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="S5 真实 LLM 冒烟（仅 2 次调用）")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    report = run()
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    print(payload)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload, encoding="utf-8")
    return 0 if report.get("all_ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

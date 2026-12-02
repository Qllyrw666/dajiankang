"""S7：在线黄金路径冒烟（真实 Neo4j / Milvus / BGE-M3 / DeepSeek）。

定位：发布前 / nightly 的**连通性与端到端可用性**冒烟，不做语义强断言、不评分。
- 只跑固定 1~2 条黄金问题，LLM 调用硬上限（默认 2 次），绝不批量烧调用；
- `DEEPSEEK_API_KEY` 未配置时 **SKIP（退出码 2）**，SKIP 不计为通过；
- 不纳入 pytest 全量回归（避免每次回归都产生真实调用与模型加载）；
- 报告写入 `eval/reports/online_smoke_*.md`，不记录密钥、不记录完整提示词。

用法::

    py -3.12 eval/run_online_smoke.py              # 默认 1 条黄金问题（1 次 LLM 调用）
    py -3.12 eval/run_online_smoke.py --cases 2    # 2 条（最多 2 次调用）
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

# 允许直接以脚本方式运行
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.settings import PROJECT_ROOT, get_settings  # noqa: E402

from contexts.medical_qa.composition import build_service, kb_version_provider  # noqa: E402
from contexts.medical_qa.domain.enums import AnswerStatus  # noqa: E402
from contexts.medical_qa.domain.ports import LlmPort  # noqa: E402
from contexts.medical_qa.infrastructure.llm import OpenAILlmAdapter  # noqa: E402

__all__ = ["GOLDEN_CASES", "CountingLlm", "main"]

GOLDEN_CASES: tuple[dict[str, str], ...] = (
    {"id": "G1", "question": "难产有哪些症状？", "purpose": "固定问答：图谱 → 证据 → 中文回答"},
    {"id": "G2", "question": "高血压患者日常饮食和生活方式需要注意什么？", "purpose": "开放式：多来源与降级链"},
    {
        "id": "G3",
        "question": "难产不能吃什么？",
        "purpose": "忌吃语义：真实图谱数据应出现「腐竹」（防评估期望值漂移）",
        "must_contain": "腐竹",
    },
)

_FORBIDDEN_TOKENS = (
    "Traceback",
    "neo4j://",
    "NEO4J_PASSWORD",
    "LLM_API_KEY",
    "sk-",
    "cypher",
    "Cypher",
    "contexts.medical_qa",
)
_ACCEPTABLE_STATUS = {
    AnswerStatus.OK.value,
    AnswerStatus.INSUFFICIENT_EVIDENCE.value,
    AnswerStatus.FALLBACK.value,
    AnswerStatus.NO_RESULT.value,
}


class LlmCallBudgetExceeded(RuntimeError):
    """真实 LLM 调用超预算；宁可失败也不越界烧调用。"""


class CountingLlm:
    """LLM 调用计数 + 硬预算；实现 ``LlmPort``，不改变调用语义。"""

    def __init__(self, inner: LlmPort, limit: int) -> None:
        self._inner = inner
        self._limit = max(0, int(limit))
        self.calls = 0

    def chat(self, system: str, user: str) -> str:
        if self.calls >= self._limit:
            raise LlmCallBudgetExceeded(f"LLM 调用超过预算 {self._limit}")
        self.calls += 1
        return self._inner.chat(system, user)

    def ping(self) -> bool:
        return bool(self._inner.ping())


@dataclass
class OnlineResult:
    case_id: str
    question: str
    purpose: str
    status: str
    reliability: str
    sources: list[str]
    evidence_count: int
    llm_calls: int
    elapsed_seconds: float
    passed: bool
    failures: list[str]
    excerpt: str


def _run_case(case: dict[str, str], max_calls: int) -> OnlineResult:
    settings = get_settings()
    counter = CountingLlm(OpenAILlmAdapter(settings=settings), max_calls)
    service = build_service(settings=settings, overrides={"llm": counter})

    started = time.perf_counter()
    answer = service.ask(case["question"])
    elapsed = time.perf_counter() - started

    rendered = answer.render()
    sources = list(answer.to_public_dict().get("sources") or [])
    failures: list[str] = []
    if answer.status.value not in _ACCEPTABLE_STATUS:
        failures.append(f"状态不可接受: {answer.status.value}")
    if not answer.text.strip():
        failures.append("回答文本为空")
    if not sources:
        failures.append("无任何来源依据")
    if "不构成诊断" not in rendered:
        failures.append("缺少健康咨询边界提示")
    must = str(case.get("must_contain") or "")
    if must and must not in rendered:
        failures.append(f"缺少真实数据关键词: {must}")
    hits = [token for token in _FORBIDDEN_TOKENS if token in rendered]
    if hits:
        failures.append(f"对外内容命中内部信息: {hits}")
    if counter.calls > max_calls:
        failures.append("LLM 调用超出预算")

    return OnlineResult(
        case_id=case["id"],
        question=case["question"],
        purpose=case["purpose"],
        status=answer.status.value,
        reliability=answer.reliability.value,
        sources=sources,
        evidence_count=len(answer.evidence),
        llm_calls=counter.calls,
        elapsed_seconds=elapsed,
        passed=not failures,
        failures=failures,
        excerpt=" ".join(answer.text.split())[:220],
    )


def _render(results: list[OnlineResult], max_calls: int, model: str, kb_version: str) -> str:
    total = len(results)
    passed = sum(1 for result in results if result.passed)
    lines = [
        "# S7 在线黄金路径冒烟",
        "",
        f"> 时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}　"
        f"模型：`{model}`　知识库版本：`{kb_version or '未知'}`",
        f"> 依赖：真实 Neo4j / Milvus Lite / BGE-M3 / DeepSeek　LLM 调用上限：{max_calls} 次/条",
        "> 说明：只验证连通性与端到端可用性，不做语义强断言；SKIP 不计为通过。",
        "",
        "## 结果",
        "",
        "| 用例 | 问题 | 状态 | 可靠性 | 来源 | 依据数 | LLM 调用 | 耗时 | 结果 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for result in results:
        lines.append(
            f"| {result.case_id} | {result.question} | {result.status} | {result.reliability} "
            f"| {'、'.join(result.sources) or '-'} | {result.evidence_count} | {result.llm_calls} "
            f"| {result.elapsed_seconds:.2f}s | {'PASS' if result.passed else 'FAIL'} |"
        )
    lines += ["", f"**汇总：{passed}/{total} 通过**", "", "## 回答摘要（人工评审用）", ""]
    for result in results:
        lines += [f"### {result.case_id}　{result.question}", "", result.excerpt or "（空）", ""]
    failures = [(r.case_id, r.failures) for r in results if r.failures]
    lines += ["## 失败明细", ""]
    if not failures:
        lines.append("无。")
    else:
        for case_id, items in failures:
            lines.append(f"- **{case_id}**")
            lines.extend(f"  - {item}" for item in items)
    lines.append("")
    return "\n".join(lines)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="S7 在线黄金路径冒烟（真实依赖 + 真实 LLM）")
    parser.add_argument("--cases", type=int, default=1, choices=(1, 2, 3), help="黄金问题条数（1~3）")
    parser.add_argument("--max-calls", type=int, default=2, help="每条用例的 LLM 调用上限")
    parser.add_argument("--out", type=Path, default=PROJECT_ROOT / "eval" / "reports")
    parser.add_argument("--no-write", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    settings = get_settings()
    if not settings.llm_api_key.get_secret_value():
        print("[S7 在线冒烟] SKIP：未配置 DEEPSEEK_API_KEY（SKIP 不计为通过）")
        return 2

    cases = GOLDEN_CASES[: args.cases]
    results: list[OnlineResult] = []
    for case in cases:
        try:
            result = _run_case(case, args.max_calls)
        except Exception as exc:  # 环境问题如实记录，不伪装成通过
            result = OnlineResult(
                case_id=case["id"],
                question=case["question"],
                purpose=case["purpose"],
                status="error",
                reliability="unknown",
                sources=[],
                evidence_count=0,
                llm_calls=0,
                elapsed_seconds=0.0,
                passed=False,
                failures=[f"执行异常: {type(exc).__name__}"],
                excerpt="",
            )
        results.append(result)
        print(
            f"[S7 在线冒烟] {result.case_id} status={result.status} "
            f"llm_calls={result.llm_calls} {result.elapsed_seconds:.2f}s "
            f"{'PASS' if result.passed else 'FAIL'}"
        )
        for failure in result.failures:
            print(f"  - {failure}")

    if not args.no_write:
        args.out.mkdir(parents=True, exist_ok=True)
        path = args.out / f"online_smoke_{datetime.now().strftime('%Y%m%d-%H%M%S')}.md"
        path.write_text(
            _render(results, args.max_calls, settings.llm_model, kb_version_provider()),
            encoding="utf-8",
        )
        print(f"[S7 在线冒烟] 报告: {path}")

    return 0 if all(result.passed for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

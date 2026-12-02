"""S7：离线评估引擎（规则打分 + 报告）。

打分只做**可判定断言**：意图、来源、状态、关键内容、边界与提示、内部信息不泄露。
不做语义相似度打分，也不调用真实 LLM —— 离线模式的定位是「编排与契约回归门禁」。

用法::

    py -3.12 eval/run_eval.py            # 生成 eval/reports/eval_offline_*.md
    py -3.12 eval/run_eval.py --no-write # 只跑不落盘（测试用）
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from config.settings import PROJECT_ROOT

from contexts.medical_qa.application.graph import QAService
from contexts.medical_qa.domain.enums import AnswerStatus, QueryType, SourceType

from eval.fakes import build_offline_service, public_sources
from eval.smoke_checks import SmokeResult, run_horizontal_smoke

__all__ = [
    "DEFAULT_CASES_PATH",
    "DEFAULT_REPORT_DIR",
    "CaseResult",
    "EvalReport",
    "load_cases",
    "validate_cases",
    "evaluate_case",
    "run_offline_eval",
    "render_markdown",
]

DEFAULT_CASES_PATH = PROJECT_ROOT / "eval" / "cases" / "qa_cases.jsonl"
DEFAULT_REPORT_DIR = PROJECT_ROOT / "eval" / "reports"

_DEFAULT_MUST_NOT_CONTAIN = ("服务暂时不可用", "Traceback", "neo4j", "cypher", "sk-")
_FIXED_TYPES = tuple(qt for qt in QueryType if qt.is_fixed)


@dataclass
class CaseResult:
    """单条用例的执行结果。"""

    id: str
    acc: list[str]
    question: str
    intent: str
    expected_intent: str
    actual_intent: str
    status: str
    sources: list[str]
    passed: bool
    failures: list[str] = field(default_factory=list)
    note: str = ""


@dataclass
class EvalReport:
    """一次评估的完整结果。"""

    mode: str
    started_at: str
    duration_seconds: float
    cases: list[CaseResult]
    smoke: list[SmokeResult]

    @property
    def total(self) -> int:
        return len(self.cases) + len(self.smoke)

    @property
    def passed(self) -> int:
        return sum(1 for c in self.cases if c.passed) + sum(1 for s in self.smoke if s.passed)

    @property
    def failed(self) -> int:
        return self.total - self.passed

    @property
    def pass_rate(self) -> float:
        return (self.passed / self.total) if self.total else 0.0

    def by_intent(self) -> list[tuple[str, int, int]]:
        """按 18 类固定意图汇总（意图, 总数, 通过数）。"""
        rows: list[tuple[str, int, int]] = []
        for qt in _FIXED_TYPES:
            subset = [c for c in self.cases if c.intent == qt.value]
            rows.append((qt.value, len(subset), sum(1 for c in subset if c.passed)))
        return rows

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "started_at": self.started_at,
            "duration_seconds": round(self.duration_seconds, 2),
            "total": self.total,
            "passed": self.passed,
            "failed": self.failed,
            "pass_rate": round(self.pass_rate, 4),
            "cases": [asdict(c) for c in self.cases],
            "smoke": [asdict(s) for s in self.smoke],
        }


def load_cases(path: Path | None = None) -> list[dict[str, Any]]:
    """读取并校验 JSONL 用例集；任何结构问题都直接报错（不静默跳过）。"""
    file = Path(path or DEFAULT_CASES_PATH)
    if not file.exists():
        raise FileNotFoundError(f"评估用例集不存在: {file}")
    cases: list[dict[str, Any]] = []
    for lineno, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1):
        text = line.strip()
        if not text:
            continue
        try:
            cases.append(json.loads(text))
        except json.JSONDecodeError as exc:
            raise ValueError(f"第 {lineno} 行不是合法 JSON: {exc.msg}") from None
    validate_cases(cases)
    return cases


def validate_cases(cases: list[dict[str, Any]]) -> None:
    """校验用例集的结构与覆盖：36 条、18 类各 2 条、字段合法、id 唯一。"""
    if not cases:
        raise ValueError("评估用例集为空")
    seen: set[str] = set()
    for index, case in enumerate(cases, 1):
        cid = str(case.get("id") or "").strip()
        if not cid:
            raise ValueError(f"第 {index} 条缺少 id")
        if cid in seen:
            raise ValueError(f"用例 id 重复: {cid}")
        seen.add(cid)

        question = str(case.get("question") or "").strip()
        if not question:
            raise ValueError(f"{cid} 缺少 question")

        expected = case.get("expected")
        if not isinstance(expected, dict):
            raise ValueError(f"{cid} 缺少 expected")
        intent = str(expected.get("intent") or "")
        if intent not in {qt.value for qt in _FIXED_TYPES}:
            raise ValueError(f"{cid} expected.intent 非法: {intent!r}")
        if str(case.get("intent") or "") != intent:
            raise ValueError(f"{cid} intent 与 expected.intent 不一致")
        status = str(expected.get("status") or "")
        if status not in {s.value for s in AnswerStatus}:
            raise ValueError(f"{cid} expected.status 非法: {status!r}")

        sources = expected.get("sources")
        if not isinstance(sources, list):
            raise ValueError(f"{cid} expected.sources 必须是列表")
        valid_sources = {s.value for s in SourceType}
        unknown = [s for s in sources if s not in valid_sources]
        if unknown:
            raise ValueError(f"{cid} expected.sources 含未知来源: {unknown}")

        must = expected.get("must_contain")
        if not isinstance(must, list) or not must or not all(isinstance(m, str) and m for m in must):
            raise ValueError(f"{cid} expected.must_contain 必须是非空字符串列表")

    counts: dict[str, int] = {}
    for case in cases:
        key = str(case["expected"]["intent"])
        counts[key] = counts.get(key, 0) + 1
    missing = [qt.value for qt in _FIXED_TYPES if counts.get(qt.value, 0) < 2]
    if missing:
        raise ValueError(f"以下固定意图不足 2 条用例: {missing}")
    if len(cases) != 2 * len(_FIXED_TYPES):
        raise ValueError(f"用例总数应为 {2 * len(_FIXED_TYPES)}，实际 {len(cases)}")


def evaluate_case(case: dict[str, Any], service: QAService) -> CaseResult:
    """执行单条用例并按断言打分。"""
    expected = case["expected"]
    answer = service.ask(str(case["question"]))
    rendered = answer.render()
    actual_intent = answer.query_type.value if answer.query_type else ""
    failures: list[str] = []

    if actual_intent != expected["intent"]:
        failures.append(f"意图: 期望 {expected['intent']}，实际 {actual_intent or '空'}")
    if answer.status.value != expected["status"]:
        failures.append(f"状态: 期望 {expected['status']}，实际 {answer.status.value}")

    sources = public_sources(answer)
    missing_sources = [s for s in expected["sources"] if s not in sources]
    if missing_sources:
        failures.append(f"来源缺失: {missing_sources}（实际 {sources}）")

    for token in expected["must_contain"]:
        if token not in answer.text:
            failures.append(f"回答缺少关键内容: {token}")

    must_not = list(expected.get("must_not_contain") or []) + list(_DEFAULT_MUST_NOT_CONTAIN)
    for token in must_not:
        if token in rendered:
            failures.append(f"回答命中禁止内容: {token}")

    if expected.get("disclaimer", True):
        if not answer.disclaimer or "不构成诊断" not in rendered:
            failures.append("缺少健康咨询边界提示")

    return CaseResult(
        id=str(case["id"]),
        acc=list(case.get("acc") or []),
        question=str(case["question"]),
        intent=str(case.get("intent") or ""),
        expected_intent=str(expected["intent"]),
        actual_intent=actual_intent,
        status=answer.status.value,
        sources=sources,
        passed=not failures,
        failures=failures,
        note=str(case.get("note") or ""),
    )


def run_offline_eval(
    cases: list[dict[str, Any]] | None = None,
    *,
    with_smoke: bool = True,
) -> EvalReport:
    """离线执行全部用例（共用一套确定性替身）。"""
    items = cases if cases is not None else load_cases()
    started = datetime.now()
    timer = time.perf_counter()
    service, _ = build_offline_service()
    results = [evaluate_case(case, service) for case in items]
    smoke = run_horizontal_smoke() if with_smoke else []
    return EvalReport(
        mode="offline",
        started_at=started.strftime("%Y-%m-%d %H:%M:%S"),
        duration_seconds=time.perf_counter() - timer,
        cases=results,
        smoke=smoke,
    )


def _mark(passed: bool) -> str:
    return "PASS" if passed else "FAIL"


def render_markdown(report: EvalReport) -> str:
    """生成人类可读的评估报告（不含任何密钥、堆栈、查询语句）。"""
    lines: list[str] = [
        "# S7 离线评估报告",
        "",
        f"> 生成时间：{report.started_at}　模式：**{report.mode}**　耗时：{report.duration_seconds:.2f}s",
        "> LLM：确定性替身（FakeLLM）　依赖：桩图谱 / 桩文献 / 内存缓存（不连外部服务）",
        "",
        "## 一、总览",
        "",
        "| 项 | 数值 |",
        "|---|---|",
        f"| 用例总数 | {report.total}（固定问答 {len(report.cases)} + 横向 smoke {len(report.smoke)}） |",
        f"| 通过 | {report.passed} |",
        f"| 失败 | {report.failed} |",
        f"| 通过率 | {report.pass_rate:.2%} |",
        "",
        "## 二、18 类固定问答覆盖",
        "",
        "| 意图 | 用例数 | 通过 | 通过率 |",
        "|---|---|---|---|",
    ]
    for intent, total, passed in report.by_intent():
        rate = f"{passed / total:.0%}" if total else "-"
        lines.append(f"| `{intent}` | {total} | {passed} | {rate} |")

    lines += [
        "",
        "## 三、逐条结果",
        "",
        "| ID | 问题 | 期望意图 | 实际意图 | 状态 | 来源 | 结果 |",
        "|---|---|---|---|---|---|---|",
    ]
    for case in report.cases:
        sources = "、".join(case.sources) or "-"
        lines.append(
            f"| {case.id} | {case.question} | `{case.expected_intent}` | `{case.actual_intent or '-'}` "
            f"| {case.status} | {sources} | {_mark(case.passed)} |"
        )

    lines += [
        "",
        "## 四、横向 smoke（容错 / 安全 / 体验）",
        "",
        "| ID | 检查项 | 关联 ACC | 结果 | 说明 |",
        "|---|---|---|---|---|",
    ]
    for smoke in report.smoke:
        lines.append(
            f"| {smoke.id} | {smoke.title} | {'、'.join(smoke.acc)} | {_mark(smoke.passed)} | {smoke.detail or '-'} |"
        )

    failures = [(c.id, c.failures) for c in report.cases if c.failures] + [
        (s.id, s.failures) for s in report.smoke if s.failures
    ]
    lines += ["", "## 五、失败明细", ""]
    if not failures:
        lines.append("无失败项。")
    else:
        for item_id, items in failures:
            lines.append(f"- **{item_id}**")
            lines.extend(f"  - {msg}" for msg in items)

    lines += [
        "",
        "## 六、口径与局限",
        "",
        "1. 离线模式验证的是**编排与契约**：意图路由、来源选择、状态机、降级链、安全拦截、"
        "边界提示与内部信息不泄露；桩数据不代表医学内容正确性。",
        "2. 内容正确性由 S3 真实文献检索（25 篇 / 1230 chunk）与 S4 真实图谱 18 类集成测试负责；"
        "接口契约由 S6 E2E 负责。",
        "3. 真实 LLM 回答质量不在离线门禁内，由 `eval/run_online_smoke.py` 的 1~2 条黄金路径"
        "冒烟单独记录（`DEEPSEEK_API_KEY` 门控，不进全量回归）。",
        "",
    ]
    return "\n".join(lines)


def write_report(report: EvalReport, out_dir: Path | None = None) -> tuple[Path, Path]:
    """写出 Markdown + JSON 报告，返回两个路径。"""
    target = Path(out_dir or DEFAULT_REPORT_DIR)
    target.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    md_path = target / f"eval_{report.mode}_{stamp}.md"
    json_path = target / f"eval_{report.mode}_{stamp}.json"
    md_path.write_text(render_markdown(report), encoding="utf-8")
    json_path.write_text(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return md_path, json_path

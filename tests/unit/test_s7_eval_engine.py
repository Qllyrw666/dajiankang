"""S7 批次 7.1 单测：离线评估引擎与横向 smoke。

锁定：
- 36 条用例 + 15 条横向 smoke 全离线通过（CI 默认门禁）；
- 打分能真实检出失败（意图、关键内容、禁止内容），不是"永远 PASS"；
- 报告含总览/覆盖/明细/局限，且不泄露内部信息；
- CLI 退出码语义正确（全通过 0、未知用例 2）。
"""

from __future__ import annotations

import copy
import json
import re

import pytest

from config.settings import PROJECT_ROOT

from eval.evaluator import (
    evaluate_case,
    load_cases,
    render_markdown,
    run_offline_eval,
    write_report,
)
from eval.fakes import build_offline_service
from eval.run_eval import main
from eval.smoke_checks import SMOKE_CHECKS, run_horizontal_smoke, smoke_ids

pytestmark = pytest.mark.unit


def test_offline_eval_passes_all_cases_and_smoke() -> None:
    report = run_offline_eval()
    failures = [
        f"{case.id}: {case.failures}" for case in report.cases if not case.passed
    ] + [f"{smoke.id}: {smoke.failures}" for smoke in report.smoke if not smoke.passed]
    assert report.total == 51  # 36 用例 + 15 横向 smoke
    assert report.failed == 0, "离线评估存在失败项:\n" + "\n".join(failures)


def test_every_fixed_intent_is_fully_covered() -> None:
    report = run_offline_eval()
    rows = report.by_intent()
    assert len(rows) == 18
    assert all(total == 2 and passed == 2 for _, total, passed in rows)


def test_evaluator_detects_intent_mismatch() -> None:
    case = copy.deepcopy(load_cases()[0])
    case["expected"]["intent"] = "disease_cause"
    service, _ = build_offline_service()
    result = evaluate_case(case, service)
    assert not result.passed
    assert any("意图" in msg for msg in result.failures)


def test_evaluator_detects_missing_content() -> None:
    case = copy.deepcopy(load_cases()[0])
    case["expected"]["must_contain"] = ["不存在的关键词"]
    service, _ = build_offline_service()
    result = evaluate_case(case, service)
    assert not result.passed
    assert any("关键内容" in msg for msg in result.failures)


def test_evaluator_detects_forbidden_content() -> None:
    case = copy.deepcopy(load_cases()[0])
    case["expected"]["must_not_contain"] = ["资料显示"]
    service, _ = build_offline_service()
    result = evaluate_case(case, service)
    assert not result.passed
    assert any("禁止内容" in msg for msg in result.failures)


def test_smoke_registry_ids_are_unique_and_stable() -> None:
    ids = smoke_ids()
    assert ids == tuple(sorted(SMOKE_CHECKS))
    assert len(ids) == len(set(ids)) == 15


def test_horizontal_smoke_all_pass() -> None:
    results = run_horizontal_smoke()
    assert len(results) == 15
    assert all(result.passed for result in results), [
        (r.id, r.failures) for r in results if not r.passed
    ]


def test_markdown_report_has_required_sections_and_no_secrets() -> None:
    text = render_markdown(run_offline_eval())
    for section in ("S7 离线评估报告", "总览", "18 类固定问答覆盖", "逐条结果", "横向 smoke", "口径与局限"):
        assert section in text
    for forbidden in ("sk-", "Traceback", "NEO4J_PASSWORD", "LLM_API_KEY"):
        assert forbidden not in text


def test_write_report_creates_markdown_and_json(tmp_path) -> None:
    report = run_offline_eval()
    md_path, json_path = write_report(report, tmp_path)
    assert md_path.exists() and json_path.exists()
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["total"] == 51
    assert payload["failed"] == 0
    assert len(payload["cases"]) == 36
    assert len(payload["smoke"]) == 15


def test_cli_exit_codes(capsys) -> None:
    assert main(["--no-write"]) == 0
    assert main(["--no-write", "--case", "NOT_A_CASE"]) == 2
    captured = capsys.readouterr()
    assert "未知用例 ID" in captured.err


def test_contexts_and_scripts_never_import_eval() -> None:
    """评估包只能单向依赖业务代码；生产路径不得反向依赖 eval。"""
    pattern = re.compile(r"^\s*(from|import)\s+eval\b", re.MULTILINE)
    offenders: list[str] = []
    scanned = 0
    for base in ("contexts", "scripts"):
        for path in (PROJECT_ROOT / base).rglob("*.py"):
            scanned += 1
            if pattern.search(path.read_text(encoding="utf-8")):
                offenders.append(str(path.relative_to(PROJECT_ROOT)))
    # 扫描计数守卫：目录改名/文件缺失时 offenders 恒为空，必须先证明真的扫到了东西
    assert scanned >= 30, f"只扫描到 {scanned} 个生产模块，守护可能空转"
    assert offenders == [], f"以下生产代码反向依赖 eval: {offenders}"

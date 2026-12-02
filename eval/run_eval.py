"""S7：离线评估 CLI。

示例::

    py -3.12 eval/run_eval.py                          # 全量离线评估并落盘报告
    py -3.12 eval/run_eval.py --no-write               # 只跑不落盘
    py -3.12 eval/run_eval.py --case C01 --case C21    # 只跑指定用例（调试）
    py -3.12 eval/run_eval.py --json                   # 额外输出 JSON 到 stdout

退出码：0 全部通过；1 存在失败项；2 用例集/执行错误。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# 允许 `py -3.12 eval/run_eval.py` 直接运行（脚本模式下 sys.path[0] 是 eval/）
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval.evaluator import (  # noqa: E402
    DEFAULT_CASES_PATH,
    DEFAULT_REPORT_DIR,
    load_cases,
    run_offline_eval,
    write_report,
)

__all__ = ["main"]


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="S7 离线评估（36 条用例 + 横向 smoke）")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH, help="用例集 JSONL 路径")
    parser.add_argument("--out", type=Path, default=DEFAULT_REPORT_DIR, help="报告输出目录")
    parser.add_argument("--no-write", action="store_true", help="不写报告文件")
    parser.add_argument("--no-smoke", action="store_true", help="跳过横向 smoke")
    parser.add_argument("--case", action="append", default=[], help="只跑指定用例 ID（可重复）")
    parser.add_argument("--json", action="store_true", help="向 stdout 输出 JSON 结果")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        cases = load_cases(args.cases)
    except (FileNotFoundError, ValueError) as exc:
        print(f"[S7 评估] 用例集加载失败: {exc}", file=sys.stderr)
        return 2

    selected = cases
    if args.case:
        wanted = set(args.case)
        selected = [case for case in cases if case["id"] in wanted]
        missing = sorted(wanted - {case["id"] for case in selected})
        if missing:
            print(f"[S7 评估] 未知用例 ID: {missing}", file=sys.stderr)
            return 2

    report = run_offline_eval(selected, with_smoke=not args.no_smoke and not args.case)

    print(f"[S7 评估] 模式: {report.mode}")
    print(f"[S7 评估] 用例: {len(report.cases)}　横向 smoke: {len(report.smoke)}")
    print(f"[S7 评估] 通过: {report.passed}/{report.total}　通过率: {report.pass_rate:.2%}")
    for case in report.cases:
        if not case.passed:
            print(f"  - FAIL {case.id} {case.question}")
            for msg in case.failures:
                print(f"      · {msg}")
    for smoke in report.smoke:
        if not smoke.passed:
            print(f"  - FAIL {smoke.id} {smoke.title}")
            for msg in smoke.failures:
                print(f"      · {msg}")

    if not args.no_write:
        md_path, json_path = write_report(report, args.out)
        print(f"[S7 评估] 报告: {md_path}")
        print(f"[S7 评估] JSON: {json_path}")

    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))

    return 0 if report.failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

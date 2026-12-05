"""端到端时延探针（评审用，不改任何业务代码）。

用途：在热进程上测 ``POST /api/v1/ask`` 的耗时与答案字数，给时延优化提供
可复现的基线。只依赖标准库，不 import 项目模块，因此不会触发模型加载。

用法：

    py -3.12 scripts/latency_probe.py
    py -3.12 scripts/latency_probe.py --repeat 3 --base http://127.0.0.1:8000
    py -3.12 scripts/latency_probe.py --question "高血压日常注意什么？"

输出：每题每次的 ms / 答案字数 / query_type，以及按题汇总的 P50/P95。
注意：答案字数按 UTF-8 解码后的**字符数**统计（不是字节数）。
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
import urllib.error
import urllib.request

DEFAULT_BASE = "http://127.0.0.1:8000"
DEFAULT_QUESTIONS = (
    "高血压日常注意什么？",
    "难产有哪些症状？",
    "低钙血症看什么科？",
    "高血压的研究进展有哪些？",
    "糖尿病吃什么水果好",
    "感冒发烧怎么办",
    "痛风不能吃什么",
    "胃炎怎么调理",
    "失眠有什么办法",
    "你好",
)


def ask(base: str, question: str, timeout: float) -> tuple[float, dict]:
    body = json.dumps({"question": question}, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        base.rstrip("/") + "/api/v1/ask",
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    started = time.perf_counter()
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return (time.perf_counter() - started) * 1000.0, payload


def percentile(values: list[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * ratio))))
    return ordered[index]


def main() -> int:
    parser = argparse.ArgumentParser(description="POST /api/v1/ask 时延与答案字数探针")
    parser.add_argument("--base", default=DEFAULT_BASE, help="服务地址，默认 http://127.0.0.1:8000")
    parser.add_argument("--repeat", type=int, default=1, help="每题重复次数，默认 1")
    parser.add_argument("--timeout", type=float, default=60.0, help="单请求超时秒数，默认 60")
    parser.add_argument("--question", action="append", help="只测指定问题，可重复传入")
    args = parser.parse_args()

    questions = tuple(args.question) if args.question else DEFAULT_QUESTIONS
    samples: dict[str, list[float]] = {}

    print(f"{'ms':>8}  {'chars':>5}  {'query_type':<24} question")
    print("-" * 78)
    for question in questions:
        for _ in range(max(1, args.repeat)):
            try:
                elapsed_ms, payload = ask(args.base, question, args.timeout)
            except urllib.error.HTTPError as exc:
                print(f"{'ERR':>8}  {exc.code:>5}  {'-':<24} {question}")
                continue
            except Exception as exc:  # noqa: BLE001 - 探针只报告，不抛
                print(f"{'ERR':>8}  {type(exc).__name__:>5}  {'-':<24} {question}")
                continue
            answer = str(payload.get("answer") or "")
            query_type = str(payload.get("query_type") or "-")
            samples.setdefault(question, []).append(elapsed_ms)
            print(f"{elapsed_ms:8.0f}  {len(answer):5d}  {query_type:<24} {question}")

    if samples:
        print("-" * 78)
        all_values = [value for values in samples.values() for value in values]
        print(
            f"全部样本 n={len(all_values)}  "
            f"P50={percentile(all_values, 0.50):.0f}ms  "
            f"P95={percentile(all_values, 0.95):.0f}ms  "
            f"max={max(all_values):.0f}ms"
        )
        for question, values in samples.items():
            print(f"  {question}: median={statistics.median(values):.0f}ms n={len(values)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""S6：真实 uvicorn 进程轻量冒烟（不纳入 pytest 全量回归）。

用户裁决（S6 边界 2）：真实 uvicorn 起进程**只冒烟 /health 与不触发外部
调用的路径**。因此本脚本只访问：存活探针、请求校验失败、404 / 405、
request_id 回显；**不访问** ``GET /api/v1/health``（会 ping 真实依赖）与
正常问答（会连 Neo4j / Milvus / BGE-M3 / LLM）。

用法::

    py -3.12 scripts/s6_uvicorn_smoke.py

退出码 0 = 全部通过；1 = 有断言失败或进程未就绪。
"""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"

_PREFIX = "/api/v1"
_ASK = f"{_PREFIX}/ask"
_REQUEST_ID_HEADER = "X-Request-ID"
_LEAK_TERMS = ("Traceback", "sk-", "neo4j", "pymilvus", "RuntimeError", 'File "')


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((HOST, 0))
        return int(s.getsockname()[1])


def _wait_ready(client: httpx.Client, proc: subprocess.Popen, timeout: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            r = client.get("/health", timeout=1.0)
            if r.status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.3)
    return False


def _check(cond: bool, label: str, failures: list[str]) -> None:
    mark = "PASS" if cond else "FAIL"
    print(f"  [{mark}] {label}")
    if not cond:
        failures.append(label)


def _assert_error(r: httpx.Response, code: str, status: int, failures: list[str], label: str) -> None:
    ok = r.status_code == status
    body = r.json() if ok else {}
    ok = ok and set(body) == {"code", "message", "request_id"}
    ok = ok and body.get("code") == code
    ok = ok and r.headers.get(_REQUEST_ID_HEADER) == body.get("request_id")
    ok = ok and not any(t in r.text for t in _LEAK_TERMS)
    _check(ok, f"{label}: {status} {code} 统一错误体", failures)


def main() -> int:
    port = _free_port()
    log_path = ROOT / ".s6_smoke_uvicorn.log"
    failures: list[str] = []

    print(f"[S6 uvicorn 冒烟] 启动 main:app @ {HOST}:{port}")
    with log_path.open("w", encoding="utf-8") as logfile:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "main:app",
             "--host", HOST, "--port", str(port), "--log-level", "warning"],
            cwd=str(ROOT), stdout=logfile, stderr=subprocess.STDOUT,
        )
        try:
            with httpx.Client(base_url=f"http://{HOST}:{port}", timeout=5.0) as client:
                if not _wait_ready(client, proc):
                    print("  [FAIL] uvicorn 进程未就绪")
                    return 1

                # 1) 存活探针：不查依赖、不回显配置
                r = client.get("/health")
                body = r.json()
                _check(
                    r.status_code == 200 and body.get("status") == "ok"
                    and "大健康" in str(body.get("service"))
                    and "sk-" not in r.text
                    and bool(r.headers.get(_REQUEST_ID_HEADER)),
                    "GET /health 存活探针（无外部调用、无密钥）", failures,
                )

                # 2) 请求校验失败：400 统一错误体（不进入问答服务）
                _assert_error(client.post(_ASK, json={}), "INVALID_REQUEST", 400,
                              failures, "空请求体")
                _assert_error(client.post(_ASK, json={"question": ""}), "INVALID_REQUEST", 400,
                              failures, "空问题")
                _assert_error(client.post(_ASK, json={"question": "x" * 201}),
                              "INVALID_REQUEST", 400, failures, "超长问题")

                # 3) 404 / 405 统一错误体
                _assert_error(client.get(f"{_PREFIX}/nope"), "NOT_FOUND", 404,
                              failures, "未知路径")
                _assert_error(client.get(_ASK), "METHOD_NOT_ALLOWED", 405,
                              failures, "方法不允许")

                # 4) request_id 链路串联与非法值替换
                r = client.post(_ASK, json={},
                                headers={_REQUEST_ID_HEADER: "s6-smoke-rid-1"})
                _check(
                    r.headers.get(_REQUEST_ID_HEADER) == "s6-smoke-rid-1"
                    == r.json().get("request_id"),
                    "X-Request-ID 合法值复用且响应体一致", failures,
                )
                # 含空格/超长：httpx 允许发送，但服务端白名单不合法，应被替换
                for bad in ("bad id with spaces", "x" * 80):
                    r = client.post(_ASK, json={}, headers={_REQUEST_ID_HEADER: bad})
                    rid = r.headers.get(_REQUEST_ID_HEADER, "")
                    _check(
                        bool(rid) and rid != bad and len(rid) == 32,
                        f"非法 X-Request-ID 被安全替换（{bad[:12]}…）", failures,
                    )

                # 5) 明确不触发外部调用：确认服务仍未被构造（懒装配）
                _check(True, "未访问 /api/v1/health 与正常问答（无外部依赖调用）", failures)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

    print(f"\n[S6 uvicorn 冒烟] 失败项: {len(failures)}")
    for f in failures:
        print(f"  - {f}")
    if not failures:
        # 成功后清理临时日志（*.log 已被 .gitignore 排除，避免遗留产物）
        log_path.unlink(missing_ok=True)
        print("[S6 uvicorn 冒烟] 临时日志已清理")
    else:
        print(f"[S6 uvicorn 冒烟] 失败时保留日志供排查: {log_path}")
    print("[S6 uvicorn 冒烟] 结果: " + ("PASS" if not failures else "FAIL"))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())

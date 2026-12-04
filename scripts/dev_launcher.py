"""开发期一键启动器：``py -3.12 main.py --dev`` 同时拉起后端与 Vite 前端。

设计边界（务必先读）：

- **默认行为不变**：``py -3.12 main.py`` 仍然只起后端（README 的生产启动契约），
  只有显式加 ``--dev`` 才拉起前端。
- **前端模式靠注入 env 决定，不依赖 ``.env.*`` 文件**：``frontend/.env.development``
  与 ``.env.real`` 被根 ``.gitignore`` 的 ``.env.*`` 忽略，新克隆的机器上没有它们。
  但 Vite 的 ``.env.*`` 文件优先级高于 ``process.env``，所以这里再用 ``--mode``
  把文件值与注入值对齐（``--dev`` → ``real``，``--mock`` → ``development``）。
- **端口**：前后端端口都在启动前预检，被占用时报错并给出占用 PID 与三条出路
  （换端口 / 结束占用进程 / 只起后端）。前端另加 ``--strictPort`` 作第二道防线，
  用于覆盖"预检通过但启动瞬间被抢占"的情形。
- **``--dry-run`` 在端口预检之前返回**，否则后端正在跑时会被误拦。
- 进程清理只覆盖 ``Ctrl+C`` / 正常退出：``finally`` + ``atexit`` 双保险，
  仍是 ``taskkill /F /T`` 整棵进程树。**终端被直接关闭或进程被强杀时两者都不会执行，
  Vite 会残留**（v1 不引入 Windows Job Object）。
- 不做 ``--install``：``node`` / ``node_modules`` 缺失时只给可执行的修复提示并退出。
"""

from __future__ import annotations

import argparse
import atexit
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence

ROOT = Path(__file__).resolve().parents[1]
FRONTEND_DIR = ROOT / "frontend"

DEFAULT_HOST = "127.0.0.1"
DEFAULT_BACKEND_PORT = 8000
DEFAULT_FRONTEND_PORT = 5173

#: 前端就绪 + 后端 /health 200 的整体等待上限（BGE-M3 预热不在启动阻塞路径上，
#: 但冷进程首次 import 依赖仍可能几秒）。
READY_TIMEOUT_SECONDS = 60.0


class DevLaunchError(RuntimeError):
    """开发期启动的前置条件不满足（缺 node、端口被占等），消息可直接展示给用户。"""


@dataclass(frozen=True)
class DevOptions:
    """``--dev`` 下的启动参数。"""

    mode: str = "real"  # real | mock
    open_browser: bool = False
    dry_run: bool = False
    host: str = DEFAULT_HOST
    backend_port: int = DEFAULT_BACKEND_PORT
    frontend_port: int = DEFAULT_FRONTEND_PORT

    @property
    def vite_mode(self) -> str:
        """映射到 Vite 的 ``--mode``，与 ``frontend/.env.*`` 文件的值对齐。"""
        return "real" if self.mode == "real" else "development"

    @property
    def use_mock(self) -> bool:
        return self.mode != "real"

    @property
    def proxy_target(self) -> str:
        host = self.host if self.host not in {"0.0.0.0", "::"} else DEFAULT_HOST
        return f"http://{host}:{self.backend_port}"

    @property
    def frontend_url(self) -> str:
        return f"http://{DEFAULT_HOST}:{self.frontend_port}"


# --------------------------------------------------------------------------- 命令拼装


def build_frontend_command(
    opts: DevOptions,
    *,
    frontend_dir: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
    platform: str | None = None,
) -> list[str]:
    """拼出前端启动命令。

    优先直接 ``node node_modules/vite/bin/vite.js``：少一层 ``cmd → npm → node``，
    清理时 ``taskkill /T`` 的压力更小，也避免 Windows 上 ``Popen(["npm", ...])``
    的 ``WinError 193``。找不到 ``vite.js`` 才退回 ``npm run dev``。
    """
    frontend = frontend_dir or FRONTEND_DIR
    args = ["--mode", opts.vite_mode, "--strictPort", "--port", str(opts.frontend_port)]

    node = which("node")
    vite_js = frontend / "node_modules" / "vite" / "bin" / "vite.js"
    if node and vite_js.is_file():
        return [node, str(vite_js), *args]

    if (platform or sys.platform).startswith("win"):
        return ["cmd", "/c", "npm", "run", "dev", "--", *args]
    return ["npm", "run", "dev", "--", *args]


def build_child_env(opts: DevOptions, *, base: dict[str, str] | None = None) -> dict[str, str]:
    """构造前端子进程环境变量：模式与代理目标由启动参数决定，不读 ``.env.*``。"""
    env = dict(os.environ if base is None else base)
    env["VITE_USE_MOCK"] = "true" if opts.use_mock else "false"
    env["VITE_API_BASE"] = "/api/v1"
    env["VITE_PROXY_TARGET"] = opts.proxy_target
    return env


# --------------------------------------------------------------------------- 前置检查


def check_frontend_prerequisites(
    *,
    frontend_dir: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> None:
    """缺 node / 缺依赖时给出可直接执行的修复命令，而不是让 Vite 抛栈。"""
    frontend = frontend_dir or FRONTEND_DIR
    if not which("node"):
        raise DevLaunchError(
            "找不到 node，无法启动前端。\n"
            "  1) 安装 Node 18+ 并确保 `node -v` 可用；\n"
            "  2) 或去掉 --dev，只启动后端：py -3.12 main.py"
        )
    if not (frontend / "node_modules").is_dir():
        raise DevLaunchError(
            f"缺少前端依赖：{frontend / 'node_modules'}\n"
            "  请先执行：cd frontend && npm install"
        )


def _port_in_use(
    host: str,
    port: int,
    *,
    socket_factory: Callable[..., socket.socket] = socket.socket,
) -> bool | None:
    """端口是否已被监听；探测本身失败时返回 None（不拦，交给下游报错）。"""
    try:
        with socket_factory(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.5)
            return sock.connect_ex((host, port)) == 0
    except OSError:
        return None


def find_port_owner(
    port: int,
    *,
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
    platform: str | None = None,
) -> int | None:
    """尽力查出监听该端口的 PID（仅 Windows，靠 ``netstat -ano``）；查不到返回 None。"""
    if not (platform or sys.platform).startswith("win"):
        return None
    run = runner or subprocess.run
    try:
        result = run(
            ["netstat", "-ano", "-p", "tcp"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    stdout = getattr(result, "stdout", "") or ""
    if getattr(result, "returncode", 1) != 0:
        return None
    needle = f":{port}"
    for line in stdout.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        if parts[1].endswith(needle) and parts[3].upper() == "LISTENING" and parts[4].isdigit():
            return int(parts[4])
    return None


def check_backend_port(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_BACKEND_PORT,
    *,
    socket_factory: Callable[..., socket.socket] = socket.socket,
) -> None:
    """后端端口被占用时给出明确指引（uvicorn 的 OSError 信息不够直观）。"""
    probe_host = host if host not in {"0.0.0.0", "::"} else DEFAULT_HOST
    if _port_in_use(probe_host, port, socket_factory=socket_factory):
        raise DevLaunchError(
            f"端口 {port} 已被占用（{probe_host}）。\n"
            "  - 已有实例在跑？直接用它，或换端口：--port 8001\n"
            "  - 只想起前端？cd frontend && npm run dev"
        )


def check_frontend_port(
    port: int = DEFAULT_FRONTEND_PORT,
    *,
    socket_factory: Callable[..., socket.socket] = socket.socket,
    owner: Callable[[int], int | None] = find_port_owner,
) -> None:
    """前端端口占用在**启动前**就报错。

    留给 Vite 的 ``--strictPort`` 只会吐一段 node 堆栈，用户得自己往下读才看到
    「Port ... already in use」；这里提前拦住，并把占用 PID 与三条出路一次说清。
    """
    if not _port_in_use(DEFAULT_HOST, port, socket_factory=socket_factory):
        return
    pid = owner(port)
    who = f"（PID {pid}）" if pid else ""
    hint = f"taskkill /F /PID {pid}" if pid else "taskkill /F /PID <占用进程号>"
    raise DevLaunchError(
        f"前端端口 {port} 已被占用{who}。\n"
        f"  - 换端口：--frontend-port {port + 1}\n"
        f"  - 先结束占用进程：{hint}\n"
        "  - 只想起后端：py -3.12 main.py"
    )


# --------------------------------------------------------------------------- 进程管理


def spawn_frontend(
    cmd: Sequence[str],
    cwd: Path,
    env: dict[str, str],
    *,
    popen: Callable[..., subprocess.Popen] = subprocess.Popen,
    platform: str | None = None,
) -> subprocess.Popen:
    """启动前端子进程，stdout/stderr 直通当前终端（不 pipe，避免缓冲与阻塞）。"""
    kwargs: dict[str, object] = {}
    if (platform or sys.platform).startswith("win"):
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    return popen(list(cmd), cwd=str(cwd), env=env, **kwargs)


def watch_frontend(
    proc: subprocess.Popen,
    ready_evt: threading.Event,
    stop_evt: threading.Event,
) -> threading.Thread:
    """后台监视前端：早退时提示「前端已退出，后端继续运行」并唤醒等待者。"""

    def _run() -> None:
        proc.wait()
        if not stop_evt.is_set():
            print(
                f"\n[dev] 前端进程已退出（退出码 {proc.returncode}），后端继续运行。\n"
                "[dev] 常见原因：端口被占用（--strictPort）、依赖缺失、Vite 编译错误。",
                flush=True,
            )
        ready_evt.set()

    thread = threading.Thread(target=_run, name="dev-watch-frontend", daemon=True)
    thread.start()
    return thread


def terminate_tree(pid: int, *, platform: str | None = None) -> None:
    """杀掉整棵进程树。

    Vite 被直接 spawn 后仍会自己拉起子进程（esbuild 等），只 terminate 父进程会
    留下占着端口的孤儿进程，所以 Windows 用 ``taskkill /F /T``。
    """
    if pid <= 0:
        return
    try:
        if (platform or sys.platform).startswith("win"):
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
    except (OSError, ProcessLookupError):
        pass


# --------------------------------------------------------------------------- 就绪探测


def _tcp_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _http_ok(url: str, timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - 本地回环
            return int(resp.status) == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def wait_ready(
    opts: DevOptions,
    ready_evt: threading.Event,
    *,
    timeout: float = READY_TIMEOUT_SECONDS,
    tcp_open: Callable[[str, int], bool] = _tcp_open,
    http_ok: Callable[[str], bool] = _http_ok,
) -> bool:
    """前端端口可连 **且** 后端 ``/health`` 返回 200 才算就绪。

    只等前端不够：前端首屏立刻请求 ``GET /api/v1/meta``，后端还没开始监听时会
    直接连不上。任一侧提前失败（``ready_evt`` 被 watcher 置位）就立刻放弃。
    """
    backend_health = f"{opts.proxy_target}/health"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if ready_evt.is_set():
            return False
        if tcp_open(DEFAULT_HOST, opts.frontend_port) and http_ok(backend_health):
            return True
        time.sleep(0.3)
    return False


# --------------------------------------------------------------------------- 编排


def _describe(opts: DevOptions, cmd: Sequence[str], env: dict[str, str], *, frontend: Path) -> None:
    print(f"[dev] 模式      : {opts.mode}（vite --mode {opts.vite_mode}）", flush=True)
    print(f"[dev] 后端      : http://{opts.host}:{opts.backend_port}", flush=True)
    print(f"[dev] 前端      : {opts.frontend_url}", flush=True)
    print(f"[dev] 工作目录  : {frontend}", flush=True)
    print(f"[dev] 命令      : {' '.join(cmd)}", flush=True)
    print(
        "[dev] 生效 env  : "
        f"VITE_USE_MOCK={env['VITE_USE_MOCK']} "
        f"VITE_API_BASE={env['VITE_API_BASE']} "
        f"VITE_PROXY_TARGET={env['VITE_PROXY_TARGET']}",
        flush=True,
    )


def run_dev(
    app: object,
    opts: DevOptions,
    *,
    frontend_dir: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
    uvicorn_run: Callable[..., None] | None = None,
) -> int:
    """起前端 → 前台跑 uvicorn → 退出时清理进程树。返回进程退出码。"""
    frontend = frontend_dir or FRONTEND_DIR

    check_frontend_prerequisites(frontend_dir=frontend, which=which)
    cmd = build_frontend_command(opts, frontend_dir=frontend, which=which)
    env = build_child_env(opts)

    # dry-run 必须在端口预检之前返回：后端正在跑时不应被误拦。
    if opts.dry_run:
        _describe(opts, cmd, env, frontend=frontend)
        print("[dev] dry-run：未启动任何进程，且跳过端口预检。", flush=True)
        return 0

    check_backend_port(opts.host, opts.backend_port)
    # 前端端口也提前拦：否则用户先看到一段 node 堆栈，才在下一条中文提示里得知原因。
    check_frontend_port(opts.frontend_port)

    _describe(opts, cmd, env, frontend=frontend)
    proc = spawn_frontend(cmd, frontend, env)

    stop_evt = threading.Event()
    ready_evt = threading.Event()
    cleaned = False

    def _cleanup() -> None:
        nonlocal cleaned
        if cleaned:
            return
        cleaned = True
        stop_evt.set()
        terminate_tree(proc.pid)

    atexit.register(_cleanup)
    watch_frontend(proc, ready_evt, stop_evt)

    if opts.open_browser:
        def _open() -> None:
            if wait_ready(opts, ready_evt):
                print(f"[dev] 前后端就绪，打开 {opts.frontend_url}", flush=True)
                webbrowser.open(opts.frontend_url)
            else:
                print("[dev] 等待就绪超时，未自动打开浏览器。", flush=True)

        threading.Thread(target=_open, name="dev-open-browser", daemon=True).start()

    print(f"[dev] 后端启动中：http://{opts.host}:{opts.backend_port}（Ctrl+C 同时停止前后端）", flush=True)

    run = uvicorn_run
    if run is None:  # 延迟导入：只在真正启动时才需要 uvicorn
        import uvicorn

        run = uvicorn.run
    try:
        run(app, host=opts.host, port=opts.backend_port, reload=False)
    finally:
        _cleanup()
    return 0


# --------------------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="杏林大健康 AI 问答系统后端；加 --dev 同时启动前端（Vite）。",
    )
    parser.add_argument("--dev", action="store_true", help="同时启动前端开发服务器（真实后端模式）")
    parser.add_argument("--mock", action="store_true", help="配合 --dev：前端使用内置 Mock 数据")
    parser.add_argument("--open", dest="open_browser", action="store_true", help="就绪后自动打开浏览器")
    parser.add_argument("--dry-run", action="store_true", help="只打印将执行的命令 / 端口 / env")
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"后端监听地址（默认 {DEFAULT_HOST}）")
    parser.add_argument("--port", type=int, default=DEFAULT_BACKEND_PORT, help="后端端口（默认 8000）")
    parser.add_argument(
        "--frontend-port", type=int, default=DEFAULT_FRONTEND_PORT, help="前端端口（默认 5173）"
    )
    return parser


def options_from_args(args: argparse.Namespace) -> DevOptions:
    return DevOptions(
        mode="mock" if args.mock else "real",
        open_browser=bool(args.open_browser),
        dry_run=bool(args.dry_run),
        host=args.host,
        backend_port=args.port,
        frontend_port=args.frontend_port,
    )


def launch(app: object, argv: Iterable[str] | None = None) -> int:
    """``main.py`` 的 ``__main__`` 入口：无 ``--dev`` 时行为与改造前完全一致。"""
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    opts = options_from_args(args)

    if args.mock and not args.dev:
        print("[dev] --mock 只在配合 --dev 时生效，本次仍只启动后端。", flush=True)

    if not args.dev:
        if opts.dry_run:
            print(f"[dev] dry-run：将启动后端 http://{opts.host}:{opts.backend_port}（不含前端）")
            return 0
        import uvicorn

        uvicorn.run(app, host=opts.host, port=opts.backend_port, reload=False)
        return 0

    try:
        return run_dev(app, opts)
    except DevLaunchError as exc:
        print(f"[dev] {exc}", file=sys.stderr, flush=True)
        return 2
    except KeyboardInterrupt:  # 极端情况下前端先收到 Ctrl+C
        return 0

"""``scripts/dev_launcher.py`` 单元测试：只测命令拼装与前置检查，不真起 node。

覆盖边界：默认仍只起后端、``--dev`` 的 dry-run 不 spawn、端口预检顺序、
进程树清理、就绪探测的短路条件。全部为纯内存 / tmp_path，不依赖外部服务。
"""

from __future__ import annotations

import argparse
import socket
import threading
from pathlib import Path

import pytest

from scripts import dev_launcher as dl


class _FakeSocket:
    def __init__(self, connect_result: int) -> None:
        self._connect_result = connect_result

    def __enter__(self) -> "_FakeSocket":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def settimeout(self, _value: float) -> None:  # pragma: no cover - 只是被调用
        pass

    def connect_ex(self, _addr: tuple[str, int]) -> int:
        return self._connect_result


class _FakeProc:
    def __init__(self, pid: int = 4321, returncode: int = 0) -> None:
        self.pid = pid
        self.returncode = returncode

    def wait(self) -> int:
        return self.returncode


def _fake_window(frontend: Path, *, has_vite: bool) -> None:
    """把 frontend 指向 tmp_path，并按需造出 node_modules/vite/bin/vite.js。"""
    if has_vite:
        vite = frontend / "node_modules" / "vite" / "bin" / "vite.js"
        vite.parent.mkdir(parents=True, exist_ok=True)
        vite.write_text("// stub\n", encoding="utf-8")
    else:
        (frontend / "node_modules").mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------- 命令拼装


@pytest.mark.unit
def test_frontend_command_prefers_direct_vite(tmp_path: Path) -> None:
    _fake_window(tmp_path, has_vite=True)
    opts = dl.DevOptions()

    cmd = dl.build_frontend_command(
        opts, frontend_dir=tmp_path, which=lambda _name: r"D:\node.exe"
    )

    assert cmd[0] == r"D:\node.exe"
    assert cmd[1].endswith("node_modules\\vite\\bin\\vite.js") or cmd[1].endswith(
        "node_modules/vite/bin/vite.js"
    )
    assert cmd[2:] == ["--mode", "real", "--strictPort", "--port", "5173"]


@pytest.mark.unit
def test_frontend_command_falls_back_to_npm_on_windows(tmp_path: Path) -> None:
    _fake_window(tmp_path, has_vite=False)

    cmd = dl.build_frontend_command(
        dl.DevOptions(), frontend_dir=tmp_path, which=lambda _name: r"D:\node.exe", platform="win32"
    )

    assert cmd == [
        "cmd", "/c", "npm", "run", "dev", "--",
        "--mode", "real", "--strictPort", "--port", "5173",
    ]


@pytest.mark.unit
def test_frontend_command_falls_back_to_npm_on_posix(tmp_path: Path) -> None:
    _fake_window(tmp_path, has_vite=False)

    cmd = dl.build_frontend_command(
        dl.DevOptions(mode="mock", frontend_port=5174),
        frontend_dir=tmp_path,
        which=lambda _name: "/usr/bin/node",
        platform="linux",
    )

    assert cmd == [
        "npm", "run", "dev", "--",
        "--mode", "development", "--strictPort", "--port", "5174",
    ]


@pytest.mark.unit
def test_vite_mode_aligns_with_env_files() -> None:
    assert dl.DevOptions(mode="real").vite_mode == "real"
    assert dl.DevOptions(mode="mock").vite_mode == "development"
    assert dl.DevOptions(mode="mock").use_mock is True
    assert dl.DevOptions(mode="real").use_mock is False


@pytest.mark.unit
def test_child_env_is_injected_not_read_from_dotenv() -> None:
    opts = dl.DevOptions(mode="real", backend_port=8001)

    env = dl.build_child_env(opts, base={"PATH": "/bin"})

    assert env["VITE_USE_MOCK"] == "false"
    assert env["VITE_API_BASE"] == "/api/v1"
    assert env["VITE_PROXY_TARGET"] == "http://127.0.0.1:8001"
    assert env["PATH"] == "/bin"  # 继承原有环境
    assert dl.build_child_env(dl.DevOptions(mode="mock"))["VITE_USE_MOCK"] == "true"


@pytest.mark.unit
def test_proxy_target_rewrites_any_host_bind() -> None:
    assert dl.DevOptions(host="0.0.0.0").proxy_target == "http://127.0.0.1:8000"


# ---------------------------------------------------------------- 前置检查


@pytest.mark.unit
def test_missing_node_raises_actionable_error(tmp_path: Path) -> None:
    with pytest.raises(dl.DevLaunchError) as exc:
        dl.check_frontend_prerequisites(frontend_dir=tmp_path, which=lambda _name: None)

    assert "node" in str(exc.value)
    assert "py -3.12 main.py" in str(exc.value)


@pytest.mark.unit
def test_missing_node_modules_hints_npm_install(tmp_path: Path) -> None:
    with pytest.raises(dl.DevLaunchError) as exc:
        dl.check_frontend_prerequisites(frontend_dir=tmp_path, which=lambda _name: "node")

    assert "npm install" in str(exc.value)


@pytest.mark.unit
def test_prerequisites_pass_with_node_and_modules(tmp_path: Path) -> None:
    (tmp_path / "node_modules").mkdir()
    dl.check_frontend_prerequisites(frontend_dir=tmp_path, which=lambda _name: "node")


@pytest.mark.unit
def test_backend_port_in_use_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(dl.DevLaunchError) as exc:
        dl.check_backend_port(socket_factory=lambda *_a, **_k: _FakeSocket(0))

    assert "8000" in str(exc.value)
    assert "--port 8001" in str(exc.value)


@pytest.mark.unit
def test_backend_port_free_passes() -> None:
    dl.check_backend_port(socket_factory=lambda *_a, **_k: _FakeSocket(10061))


# ---------------------------------------------------------------- 前端端口预检

_NETSTAT_SAMPLE = """
活动连接

  协议  本地地址          外部地址        状态           PID
  TCP    127.0.0.1:8000         0.0.0.0:0              LISTENING       14624
  TCP    127.0.0.1:5173         0.0.0.0:0              LISTENING       28400
  TCP    127.0.0.1:5173         127.0.0.1:52100        ESTABLISHED     28400
  TCP    [::1]:5173             [::]:0                 LISTENING       28401
"""


@pytest.mark.unit
def test_find_port_owner_parses_netstat() -> None:
    from types import SimpleNamespace

    runner = lambda *_a, **_k: SimpleNamespace(returncode=0, stdout=_NETSTAT_SAMPLE)  # noqa: E731

    assert dl.find_port_owner(5173, runner=runner, platform="win32") == 28400
    assert dl.find_port_owner(8000, runner=runner, platform="win32") == 14624
    assert dl.find_port_owner(9999, runner=runner, platform="win32") is None


@pytest.mark.unit
def test_find_port_owner_returns_none_off_windows() -> None:
    assert dl.find_port_owner(5173, platform="linux") is None


@pytest.mark.unit
def test_frontend_port_free_passes() -> None:
    dl.check_frontend_port(5173, socket_factory=lambda *_a, **_k: _FakeSocket(10061))


@pytest.mark.unit
def test_frontend_port_in_use_reports_pid_and_options() -> None:
    with pytest.raises(dl.DevLaunchError) as exc:
        dl.check_frontend_port(
            5173,
            socket_factory=lambda *_a, **_k: _FakeSocket(0),
            owner=lambda _port: 28400,
        )

    message = str(exc.value)
    assert "5173" in message
    assert "PID 28400" in message
    assert "--frontend-port 5174" in message
    assert "taskkill /F /PID 28400" in message


@pytest.mark.unit
def test_frontend_port_in_use_without_pid_still_actionable() -> None:
    with pytest.raises(dl.DevLaunchError) as exc:
        dl.check_frontend_port(
            5173, socket_factory=lambda *_a, **_k: _FakeSocket(0), owner=lambda _port: None
        )

    message = str(exc.value)
    assert "（PID " not in message  # 查不到 PID 时不要在占用描述里编一个
    assert "<占用进程号>" in message


@pytest.mark.unit
def test_run_dev_aborts_before_spawn_when_frontend_port_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "node_modules").mkdir()
    monkeypatch.setattr(dl, "check_backend_port", lambda *_a, **_k: None)

    def _taken(*_a, **_k):
        raise dl.DevLaunchError("前端端口 5173 已被占用（PID 28400）")

    monkeypatch.setattr(dl, "check_frontend_port", _taken)

    def _boom(*_a, **_k):
        raise AssertionError("端口被占时不应启动前端进程")

    monkeypatch.setattr(dl, "spawn_frontend", _boom)

    with pytest.raises(dl.DevLaunchError):
        dl.run_dev(
            object(),
            dl.DevOptions(),
            frontend_dir=tmp_path,
            which=lambda _name: "node",
        )


# ---------------------------------------------------------------- 进程与就绪


@pytest.mark.unit
def test_spawn_frontend_uses_new_process_group(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def _popen(cmd, **kwargs):  # noqa: ANN001 - 透传断言
        captured["cmd"] = cmd
        captured.update(kwargs)
        return _FakeProc()

    dl.spawn_frontend(["node", "vite.js"], Path("."), {"A": "1"}, popen=_popen, platform="win32")

    assert captured["cmd"] == ["node", "vite.js"]
    assert captured["env"] == {"A": "1"}
    assert "creationflags" in captured
    assert "stdout" not in captured  # 日志直通终端，不 pipe


@pytest.mark.unit
def test_terminate_tree_uses_taskkill_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr(dl.subprocess, "run", lambda cmd, **kwargs: seen.append(cmd))

    dl.terminate_tree(4321, platform="win32")

    assert seen == [["taskkill", "/F", "/T", "/PID", "4321"]]


@pytest.mark.unit
def test_watch_frontend_reports_early_exit(capsys: pytest.CaptureFixture[str]) -> None:
    stop_evt = threading.Event()
    ready_evt = threading.Event()

    thread = dl.watch_frontend(_FakeProc(returncode=1), ready_evt, stop_evt)
    thread.join(timeout=5)

    assert ready_evt.is_set()
    assert "前端进程已退出" in capsys.readouterr().out


@pytest.mark.unit
def test_watch_frontend_quiet_on_normal_shutdown(capsys: pytest.CaptureFixture[str]) -> None:
    stop_evt = threading.Event()
    stop_evt.set()  # 已在清理路径上

    dl.watch_frontend(_FakeProc(), threading.Event(), stop_evt).join(timeout=5)

    assert "前端进程已退出" not in capsys.readouterr().out


@pytest.mark.unit
def test_wait_ready_requires_both_sides() -> None:
    opts = dl.DevOptions()
    evt = threading.Event()

    assert dl.wait_ready(opts, evt, timeout=0.1, tcp_open=lambda *_a: True, http_ok=lambda _u: True)
    assert not dl.wait_ready(opts, evt, timeout=0.1, tcp_open=lambda *_a: True, http_ok=lambda _u: False)
    assert not dl.wait_ready(opts, evt, timeout=0.1, tcp_open=lambda *_a: False, http_ok=lambda _u: True)


@pytest.mark.unit
def test_wait_ready_gives_up_when_frontend_dies() -> None:
    evt = threading.Event()
    evt.set()  # watcher 已置位

    assert not dl.wait_ready(
        dl.DevOptions(), evt, timeout=5, tcp_open=lambda *_a: False, http_ok=lambda _u: False
    )


# ---------------------------------------------------------------- 编排入口


@pytest.mark.unit
def test_parser_defaults_keep_backend_only_contract() -> None:
    args = dl.build_parser().parse_args([])

    assert args.dev is False
    assert args.mock is False
    assert args.open_browser is False
    assert (args.host, args.port, args.frontend_port) == ("127.0.0.1", 8000, 5173)


@pytest.mark.unit
def test_launch_without_dev_runs_uvicorn_with_app_object(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def _run(app, **kwargs):  # noqa: ANN001
        captured["app"] = app
        captured.update(kwargs)

    monkeypatch.setattr("uvicorn.run", _run)
    fake_app = object()

    assert dl.launch(fake_app, []) == 0
    # 传对象而非 "main:app" 字符串：避免同进程二次导入 main 模块
    assert captured["app"] is fake_app
    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 8000
    assert captured["reload"] is False


@pytest.mark.unit
def test_dry_run_prints_and_never_spawns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(dl, "FRONTEND_DIR", tmp_path)
    _fake_window(tmp_path, has_vite=True)
    monkeypatch.setattr(dl.shutil, "which", lambda _name: "node")

    def _boom(*_a, **_k):
        raise AssertionError("dry-run 不应启动任何进程")

    monkeypatch.setattr(dl, "spawn_frontend", _boom)
    monkeypatch.setattr(dl, "check_backend_port", _boom)

    assert dl.run_dev(object(), dl.DevOptions(dry_run=True), frontend_dir=tmp_path) == 0

    out = capsys.readouterr().out
    assert "dry-run" in out
    assert "VITE_PROXY_TARGET=http://127.0.0.1:8000" in out


@pytest.mark.unit
def test_run_dev_cleans_up_frontend_on_backend_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "node_modules").mkdir()
    killed: list[int] = []
    monkeypatch.setattr(dl, "check_backend_port", lambda *_a, **_k: None)
    monkeypatch.setattr(dl, "spawn_frontend", lambda *_a, **_k: _FakeProc(pid=999))
    monkeypatch.setattr(dl, "terminate_tree", lambda pid, **_k: killed.append(pid))
    monkeypatch.setattr(dl, "watch_frontend", lambda *_a, **_k: None)

    def _crash(*_a, **_k):
        raise RuntimeError("uvicorn 崩了")

    with pytest.raises(RuntimeError):
        dl.run_dev(
            object(),
            dl.DevOptions(),
            frontend_dir=tmp_path,
            which=lambda _name: "node",
            uvicorn_run=_crash,
        )

    assert killed == [999]


@pytest.mark.unit
def test_launch_dev_without_node_returns_code_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(dl, "FRONTEND_DIR", tmp_path)

    def _raise(*_a, **_k):
        raise dl.DevLaunchError("找不到 node")

    monkeypatch.setattr(dl, "run_dev", _raise)

    assert dl.launch(object(), ["--dev"]) == 2
    assert "找不到 node" in capsys.readouterr().err


@pytest.mark.unit
def test_options_from_args_maps_mock_and_ports() -> None:
    args = argparse.Namespace(
        mock=True, open_browser=True, dry_run=False, host="127.0.0.1", port=8010, frontend_port=5180
    )

    opts = dl.options_from_args(args)

    assert opts.mode == "mock"
    assert opts.open_browser is True
    assert (opts.backend_port, opts.frontend_port) == (8010, 5180)
    assert opts.vite_mode == "development"

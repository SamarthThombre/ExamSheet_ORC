"""
tests_v2/test_control_panel.py:
Headless-safe unit tests for XAMPP-style Control Panel supervisor helpers,
desktop_launcher CLI routing, single-instance guard, log tailing, and exit IPC.
Runs cleanly without requiring an X11 display or starting a Tk event loop.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_mod(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "packaging" / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


launcher = _load_mod("test_dl_mod", "desktop_launcher.py")
control_panel = _load_mod("test_cp_mod", "control_panel.py")
updater = _load_mod("test_upd_mod", "updater.py")


def test_parse_launch_args_gui_vs_server():
    mode, opts = launcher.parse_launch_args([], env={})
    assert mode == "gui"
    assert opts.no_browser is False
    assert opts.minimized is False

    mode_srv, opts_srv = launcher.parse_launch_args(
        ["--server", "--supervised", "--host", "127.0.0.1", "--port", "8015", "--no-browser"],
        env={},
    )
    assert mode_srv == "server"
    assert opts_srv.supervised is True
    assert opts_srv.host == "127.0.0.1"
    assert opts_srv.port == 8015
    assert opts_srv.no_browser is True

    mode_env1, _ = launcher.parse_launch_args([], env={"EXAMSCAN_NO_TRAY": "1"})
    mode_env2, _ = launcher.parse_launch_args([], env={"EXAMSCAN_NO_GUI": "true"})
    assert mode_env1 == "server"
    assert mode_env2 == "server"


def test_log_classification_and_tail_cap(tmp_path):
    assert control_panel.classify_log_line("[4/4] Ready! ExamScan OCR Portal live") == "ok"
    assert control_panel.classify_log_line("2026-12-01 WARNING: warmup") == "warn"
    assert control_panel.classify_log_line("Traceback (most recent call last): ERROR") == "err"
    assert control_panel.classify_log_line("Started server process [1234]") == "info"

    log_file = tmp_path / "desktop_server.log"
    log_file.write_text("\n".join(f"line {i}" for i in range(600)) + "\n", encoding="utf-8")
    tailed = control_panel.tail_log_lines(log_file, max_lines=500)
    assert len(tailed) == 500
    assert tailed[0] == "line 100"
    assert tailed[-1] == "line 599"


def test_build_server_command_and_update_summary():
    cmd_dev = control_panel.build_server_command("127.0.0.1", 8003, frozen=False, executable="python.exe")
    assert cmd_dev[0] == "python.exe"
    assert cmd_dev[1].endswith("desktop_launcher.py")
    assert "--server" in cmd_dev and "--supervised" in cmd_dev and "--no-tray" in cmd_dev and "--no-browser" in cmd_dev

    cmd_frozen = control_panel.build_server_command("127.0.0.1", 8000, frozen=True, executable="C:\\ExamScan\\examscan_ocr.exe")
    assert cmd_frozen == [
        "C:\\ExamScan\\examscan_ocr.exe",
        "--server",
        "--supervised",
        "--host",
        "127.0.0.1",
        "--port",
        "8000",
        "--no-tray",
        "--no-browser",
    ]

    b1, t1 = control_panel.format_update_summary({"update_available": True, "latest_version": "2.6.0", "download_state": "idle"}, "2.5.0")
    assert "2.6.0" in b1 and "2.6.0" in t1
    b2, t2 = control_panel.format_update_summary({"update_available": False, "download_state": "offline"}, "2.5.0")
    assert b2 == "Offline check" and "2.5.0" in t2


def test_supervisor_start_stop_and_exit_command_ipc(tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMSCAN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("EXAMSCAN_NO_TRAY", "1")
    monkeypatch.setenv("EXAMSCAN_NO_BROWSER", "1")

    panel = control_panel.ExamScanControlPanel(
        host="127.0.0.1",
        base_port=18150,
        log_path=tmp_path / "server.log",
        auto_start=False,
        auto_open_browser=False,
    )

    # Mock build_server_command to launch a tiny Python sleep child (zero ML/network weight)
    monkeypatch.setattr(
        control_panel,
        "build_server_command",
        lambda host, port, **kw: [sys.executable, "-c", "import time; print('[4/4] Ready!', flush=True); time.sleep(10)"],
    )

    panel.start_server()
    assert panel._is_worker_alive() is True
    assert panel._worker_pid() is not None
    assert panel._server_state == "STARTING"

    # Simulate browser Exit App command via update_command.json
    updater.get_command_path().write_text(json.dumps({"action": "exit", "force": True}), encoding="utf-8")
    panel._consume_command_file()

    # Wait briefly for async stop thread to terminate child and enqueue force_quit
    deadline = time.monotonic() + 5.0
    events = []
    while time.monotonic() < deadline:
        while not panel._ui_queue.empty():
            events.append(panel._ui_queue.get_nowait())
        if any(ev[0] == "force_quit" for ev in events) and not panel._is_worker_alive():
            break
        time.sleep(0.1)

    assert not panel._is_worker_alive()
    assert any(ev[0] == "force_quit" for ev in events)


def test_single_instance_mutex_prevents_second_panel():
    if sys.platform != "win32":
        pytest.skip("Win32 mutex test runs on Windows")

    name = f"Local\\ExamScanTestMutex_{time.time_ns()}"
    acq1, h1 = control_panel.acquire_single_instance_mutex(name)
    assert acq1 is True and h1 is not None
    try:
        acq2, h2 = control_panel.acquire_single_instance_mutex(name)
        assert acq2 is False and h2 is None
    finally:
        control_panel.release_single_instance_mutex(h1)

    # Once released, can be acquired cleanly again
    acq3, h3 = control_panel.acquire_single_instance_mutex(name)
    assert acq3 is True
    control_panel.release_single_instance_mutex(h3)


def test_request_exit_stops_fast_and_drains_queue(tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMSCAN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("EXAMSCAN_NO_TRAY", "1")
    monkeypatch.setenv("EXAMSCAN_NO_BROWSER", "1")

    panel = control_panel.ExamScanControlPanel(
        host="127.0.0.1",
        base_port=18180,
        log_path=tmp_path / "server.log",
        auto_start=False,
        auto_open_browser=False,
    )
    monkeypatch.setattr(
        control_panel,
        "build_server_command",
        lambda host, port, **kw: [sys.executable, "-c", "import time; time.sleep(30)"],
    )
    panel.start_server()
    assert panel._is_worker_alive() is True

    t0 = time.monotonic()
    panel.request_exit(force=True)
    deadline = time.monotonic() + 2.5
    seen = []
    while time.monotonic() < deadline:
        while not panel._ui_queue.empty():
            seen.append(panel._ui_queue.get_nowait()[0])
        if "force_quit" in seen and not panel._is_worker_alive():
            break
        time.sleep(0.02)
    elapsed = time.monotonic() - t0

    assert not panel._is_worker_alive()
    assert "begin_exit_ui" in seen
    assert "force_quit" in seen
    assert elapsed < 2.0

    # Regression guard: _drain_ui_queue must never stop rescheduling simply because _stop_event is set
    src = (ROOT / "packaging" / "control_panel.py").read_text(encoding="utf-8")
    assert "if not self._stop_event.is_set() or self._is_worker_alive():" not in src
    assert "if ui_loop_active:" in src


def test_real_tk_mainloop_exits_cleanly_on_request_exit(tmp_path):
    tk = pytest.importorskip("tkinter")
    try:
        probe = tk.Tk()
        probe.withdraw()
        probe.destroy()
    except tk.TclError:
        pytest.skip("Tk display unavailable in headless CI")

    import subprocess

    script = f"""
import os, sys, time
from pathlib import Path
sys.path.insert(0, {json.dumps(str(ROOT / "packaging"))})
os.environ["EXAMSCAN_STATE_DIR"] = {json.dumps(str(tmp_path / "state"))}
os.environ["EXAMSCAN_NO_TRAY"] = "1"
os.environ["EXAMSCAN_NO_BROWSER"] = "1"
import control_panel
control_panel.build_server_command = lambda host, port, **kw: [sys.executable, "-c", "import time; time.sleep(20)"]
panel = control_panel.ExamScanControlPanel(
    host="127.0.0.1",
    base_port=18190,
    log_path=Path({json.dumps(str(tmp_path / "tk_exit.log"))}),
    auto_start=True,
    auto_open_browser=False,
    start_minimized=True,
)
def schedule_exit():
    if panel.root is not None:
        panel.root.after(250, lambda: panel.request_exit(force=False, from_tray=True))
    else:
        import threading
        threading.Timer(0.1, schedule_exit).start()
import threading
threading.Timer(0.15, schedule_exit).start()
t0 = time.monotonic()
panel.run()
print(f"TK_EXITED_IN={{time.monotonic() - t0:.3f}}")
"""
    t_start = time.monotonic()
    res = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=6.0)
    assert res.returncode == 0, f"Tk panel hung or crashed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert "TK_EXITED_IN=" in res.stdout
    assert (time.monotonic() - t_start) < 4.0


@pytest.mark.parametrize("mock_os,mock_plat", [("nt", "win32"), ("posix", "darwin"), ("posix", "linux")])
def test_all_five_state_dirs_match_per_os(tmp_path, monkeypatch, mock_os, mock_plat):
    import app.config as app_cfg
    import app.routers_v2 as routers_v2

    monkeypatch.delenv("EXAMSCAN_STATE_DIR", raising=False)
    fake_local = tmp_path / "LocalAppData"
    fake_xdg = tmp_path / "xdg_data"
    fake_home = tmp_path / "home"
    fake_local.mkdir(exist_ok=True)
    fake_xdg.mkdir(exist_ok=True)
    fake_home.mkdir(exist_ok=True)

    monkeypatch.setenv("LOCALAPPDATA", str(fake_local))
    monkeypatch.setenv("XDG_DATA_HOME", str(fake_xdg))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    p_cfg = app_cfg.resolve_platform_data_dir(platform_name=mock_plat, os_name=mock_os)
    p_upd = updater.get_state_dir(platform_name=mock_plat, os_name=mock_os)
    p_dl = launcher.get_state_dir(platform_name=mock_plat, os_name=mock_os)
    p_cp = control_panel.get_state_dir(platform_name=mock_plat, os_name=mock_os)
    p_api = routers_v2._get_update_state_dir(platform_name=mock_plat, os_name=mock_os)

    assert p_cfg == p_upd == p_dl == p_cp == p_api
    if mock_plat == "darwin":
        assert p_cfg == fake_home / "Library" / "Application Support" / "ExamScan"
    elif mock_os == "nt":
        assert p_cfg == fake_local / "ExamScan"
    else:
        assert p_cfg == fake_xdg / "ExamScan"


def test_macos_open_logs_folder_and_dock_hooks(tmp_path, monkeypatch):
    monkeypatch.setenv("EXAMSCAN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("EXAMSCAN_NO_TRAY", "1")
    monkeypatch.setenv("EXAMSCAN_NO_BROWSER", "1")

    panel = control_panel.ExamScanControlPanel(
        host="127.0.0.1",
        base_port=18220,
        log_path=tmp_path / "logs" / "desktop_server.log",
        auto_start=False,
        auto_open_browser=False,
    )

    popen_calls = []
    monkeypatch.setattr(panel, "_is_win_os", lambda: False)
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setattr(control_panel.subprocess, "Popen", lambda cmd, **kw: popen_calls.append(cmd))

    panel._open_logs_folder()
    assert len(popen_calls) == 1
    assert popen_calls[0][0] == "open"
    assert Path(popen_calls[0][1]) == panel.log_path.parent

    src = (ROOT / "packaging" / "control_panel.py").read_text(encoding="utf-8")
    assert "::tk::mac::Quit" in src
    assert "::tk::mac::ReopenApplication" in src


def test_posix_flock_single_instance_guard(tmp_path):
    if control_panel.os.name == "nt":
        pytest.skip("POSIX fcntl.flock test runs on macOS/Linux")

    lock_file = tmp_path / "cp.lock"
    acq1, h1 = control_panel.acquire_single_instance_mutex(lock_path=lock_file)
    assert acq1 is True and h1 is not None
    try:
        acq2, h2 = control_panel.acquire_single_instance_mutex(lock_path=lock_file)
        assert acq2 is False and h2 is None
    finally:
        control_panel.release_single_instance_mutex(h1)

    acq3, h3 = control_panel.acquire_single_instance_mutex(lock_path=lock_file)
    assert acq3 is True and h3 is not None
    control_panel.release_single_instance_mutex(h3)

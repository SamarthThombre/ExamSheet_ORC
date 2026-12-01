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

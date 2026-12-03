"""
packaging/control_panel.py:
XAMPP-style tkinter Control Panel & process supervisor for ExamScan OCR Desktop.
Supervises `examscan_ocr.exe --server`, tails server logs, coordinates
auto-updates, integrates with WindowsTrayApp, and keeps all Tk mutations strictly
on the main thread via queue.Queue.
"""

from __future__ import annotations

import ctypes
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Callable, Optional

PANEL_WINDOW_TITLE = "ExamScan OCR Control Panel"
MUTEX_NAME = "Local\\ExamScanControlPanelMutex"


def _load_local_module(module_name: str, filename: str):
    import importlib.util

    bundle_root = Path(getattr(sys, "_MEIPASS", str(Path(__file__).resolve().parent.parent)))
    candidates = [
        Path(__file__).resolve().parent / filename,
        bundle_root / "packaging" / filename,
    ]
    for path in candidates:
        if path.is_file():
            spec = importlib.util.spec_from_file_location(module_name, path)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
    return None


def classify_log_line(line: str) -> str:
    upper = (line or "").upper()
    if any(tok in upper for tok in ("ERROR", "FAILED", "TRACEBACK", "EXCEPTION", "CRITICAL")):
        return "err"
    if any(tok in upper for tok in ("WARNING", "WARN", "MISMATCH", "TIMEOUT")):
        return "warn"
    if any(tok in upper for tok in ("[PASS]", "[4/4]", "READY!", "RUNNING", "200 OK", "WARMED UP")):
        return "ok"
    return "info"


def tail_log_lines(log_path: Path, max_lines: int = 500) -> list[str]:
    if not log_path.is_file():
        return []
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []
    lines = text.splitlines()
    return lines[-max_lines:]


def build_server_command(
    host: str,
    port: int,
    frozen: Optional[bool] = None,
    executable: Optional[str] = None,
) -> list[str]:
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    exe = executable or sys.executable
    args = ["--server", "--supervised", "--host", str(host), "--port", str(int(port)), "--no-tray", "--no-browser"]
    if is_frozen:
        return [exe, *args]
    launcher_path = str(Path(__file__).resolve().parent / "desktop_launcher.py")
    return [exe, launcher_path, *args]


def is_port_in_use(host: str, port: int, timeout: float = 0.3) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, int(port))) == 0


def find_free_port(host: str, base_port: int = 8000, span: int = 11) -> int:
    for p in range(int(base_port), int(base_port) + int(span)):
        if not is_port_in_use(host, p):
            return p
    return int(base_port)


def get_state_dir(
    platform_name: Optional[str] = None,
    os_name: Optional[str] = None,
) -> Path:
    override = os.environ.get("EXAMSCAN_STATE_DIR", "").strip()
    if override:
        p = Path(override)
    elif (os.name if os_name is None else os_name) == "nt":
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        p = Path(local_app) / "ExamScan"
    elif (sys.platform if platform_name is None else platform_name) == "darwin":
        p = Path.home() / "Library" / "Application Support" / "ExamScan"
    else:
        xdg_data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        p = Path(xdg_data) / "ExamScan"
    p.mkdir(parents=True, exist_ok=True)
    return p


def acquire_single_instance_mutex(
    name: str = MUTEX_NAME,
    lock_path: Optional[Path] = None,
) -> tuple[bool, Any]:
    """
    Returns (acquired, handle).
    On Windows uses a named Win32 mutex; on macOS/Linux uses a non-blocking fcntl.flock file lock.
    """
    if os.name == "nt":
        try:
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.CreateMutexW(None, False, str(name))
            last_err = kernel32.GetLastError()
            # ERROR_ALREADY_EXISTS == 183
            if last_err == 183:
                if handle:
                    kernel32.CloseHandle(handle)
                return False, None
            return True, handle
        except Exception:
            return True, None
    try:
        import fcntl

        lock_file = Path(lock_path) if lock_path else (get_state_dir() / ".control_panel.lock")
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        fp = open(lock_file, "a+", encoding="utf-8")
        try:
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fp.seek(0)
            fp.truncate()
            fp.write(str(os.getpid()))
            fp.flush()
            return True, fp
        except OSError:
            fp.close()
            return False, None
    except Exception:
        return True, None


def release_single_instance_mutex(handle: Any) -> None:
    if not handle:
        return
    if os.name == "nt":
        try:
            ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            pass
        return
    try:
        import fcntl

        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()
    except Exception:
        pass


def focus_existing_panel(window_title: str = PANEL_WINDOW_TITLE) -> bool:
    if os.name == "nt":
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.FindWindowW(None, window_title)
            if not hwnd:
                return False
            SW_RESTORE = 9
            user32.ShowWindow(hwnd, SW_RESTORE)
            user32.SetForegroundWindow(hwnd)
            return True
        except Exception:
            return False
    if sys.platform == "darwin":
        try:
            res = subprocess.run(
                ["osascript", "-e", 'tell application "ExamScan OCR" to activate'],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
                check=False,
            )
            return res.returncode == 0
        except Exception:
            return False
    return False


def format_update_summary(status: Optional[dict[str, Any]], current_version: str) -> tuple[str, str]:
    """Returns (header_badge_text, update_section_text)."""
    if not status or not isinstance(status, dict):
        return "Up to date", f"Running latest version (v{current_version})"
    dl_state = str(status.get("download_state") or "idle")
    latest = status.get("latest_version")
    avail = bool(status.get("update_available")) and bool(latest)
    if dl_state == "checking":
        return "Checking...", "Checking GitHub Releases for updates..."
    if dl_state == "downloading":
        return f"Downloading v{latest or '?'}", f"Downloading & verifying ExamScan v{latest or '?'}..."
    if dl_state == "installing":
        return f"Installing v{latest or '?'}", "Closing server & launching silent installer..."
    if dl_state == "error":
        return "Update error", f"Update error: {status.get('error') or 'Check failed'}"
    if avail:
        size_b = status.get("size_bytes")
        size_str = f" ({float(size_b) / (1024 * 1024):.1f} MB)" if size_b else ""
        if dl_state == "ready_to_install":
            return f"Update v{latest} ready", f"Update v{latest} verified and ready to install{size_str}"
        return f"Update v{latest} available", f"ExamScan v{latest} is available{size_str}"
    if dl_state == "offline":
        return "Offline check", f"Offline mode — running v{current_version}"
    if dl_state == "disabled":
        return "Checks disabled", f"Auto-checks disabled — running v{current_version}"
    return "Up to date", f"Running latest version (v{current_version})"


def get_app_version_string() -> str:
    bundle_root = Path(getattr(sys, "_MEIPASS", str(Path(__file__).resolve().parent.parent)))
    for candidate in (bundle_root / "VERSION", Path(__file__).resolve().parent.parent / "VERSION"):
        if candidate.is_file():
            try:
                return candidate.read_text(encoding="utf-8").strip()
            except Exception:
                pass
    try:
        from app.config import settings
        return settings.APP_VERSION
    except Exception:
        return "2.5.0"


class ExamScanControlPanel:
    """XAMPP-style desktop Control Panel supervising the FastAPI/ONNX worker process."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        base_port: int = 8000,
        log_path: Optional[Path] = None,
        icon_path: Optional[Path] = None,
        auto_start: bool = True,
        auto_open_browser: bool = True,
        start_minimized: bool = False,
        api_key: Optional[str] = None,
    ):
        self.host = host
        self.base_port = int(base_port)
        self.port = find_free_port(host, self.base_port, span=11)
        self.api_key = api_key or os.environ.get("ADMIN_API_KEY", "ep_admin_master_secret_key_deploy2")
        self.version = get_app_version_string()

        self.state_dir = get_state_dir()
        self.log_path = log_path or (self.state_dir / "logs" / "desktop_server.log")
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = self.state_dir / "jobs.db"

        bundle_root = Path(getattr(sys, "_MEIPASS", str(Path(__file__).resolve().parent.parent)))
        default_icon = bundle_root / "packaging" / "examscan.ico"
        if not default_icon.is_file():
            default_icon = Path(__file__).resolve().parent / "examscan.ico"
        self.icon_path = icon_path or default_icon

        self.auto_start = auto_start
        self.auto_open_browser = auto_open_browser
        self.start_minimized = start_minimized

        self._ui_queue: queue.Queue = queue.Queue()
        self._stop_event = threading.Event()
        self._worker_proc: Optional[subprocess.Popen] = None
        self._worker_lock = threading.Lock()
        self._server_state = "STOPPED"
        self._active_jobs = 0
        self._browser_opened_for_run = False
        self._shown_hide_balloon = False
        self._log_file_pos = 0
        self._exiting = False
        self._update_in_progress = False

        self.updater_mod = _load_local_module("examscan_updater", "updater.py")
        self.tray_cls = None
        if os.name == "nt" and os.environ.get("EXAMSCAN_NO_TRAY", "").lower() not in {"1", "true", "yes"}:
            tray_mod = _load_local_module("examscan_win_tray", "win_tray.py")
            self.tray_cls = getattr(tray_mod, "WindowsTrayApp", None) if tray_mod else None
        self.tray_app = None

        self.root = None
        self._latest_update_status: dict[str, Any] = {}

    @property
    def api_base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def ui_url(self) -> str:
        return f"{self.api_base_url}/ui/"

    def _enqueue(self, kind: str, payload: Any = None) -> None:
        self._ui_queue.put((kind, payload))

    def append_supervisor_log(self, msg: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self._enqueue("log_line", f"[{stamp}] [ControlPanel] {msg}")

    def _query_json(self, path: str, method: str = "GET", body: Optional[bytes] = None, timeout: float = 1.8) -> Optional[dict[str, Any]]:
        url = f"{self.api_base_url}{path}"
        headers = {"X-API-Key": self.api_key}
        if body is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None

    def _is_worker_alive(self) -> bool:
        with self._worker_lock:
            return self._worker_proc is not None and self._worker_proc.poll() is None

    def _worker_pid(self) -> Optional[int]:
        with self._worker_lock:
            if self._worker_proc is not None and self._worker_proc.poll() is None:
                return self._worker_proc.pid
        return None

    def start_server(self) -> None:
        with self._worker_lock:
            if self._worker_proc is not None and self._worker_proc.poll() is None:
                return
            self.port = find_free_port(self.host, self.base_port, span=11)
            self._browser_opened_for_run = False
            self._server_state = "STARTING"
            self._active_jobs = 0

            try:
                if self.log_path.is_file() and self.log_path.stat().st_size > 2 * 1024 * 1024:
                    self.log_path.write_text("", encoding="utf-8")
                    self._log_file_pos = 0
                elif self.log_path.is_file():
                    self._log_file_pos = self.log_path.stat().st_size
            except Exception:
                self._log_file_pos = 0

            cmd = build_server_command(self.host, self.port)
            env = os.environ.copy()
            env["HOST"] = self.host
            env["PORT"] = str(self.port)
            env["EXAMSCAN_NO_TRAY"] = "1"
            env["EXAMSCAN_NO_BROWSER"] = "1"
            env["EXAMSCAN_SUPERVISED"] = "1"

            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
            log_fp = open(self.log_path, "a", encoding="utf-8", buffering=1)
            try:
                self._worker_proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=log_fp,
                    stderr=subprocess.STDOUT,
                    env=env,
                    creationflags=creationflags,
                )
                self._worker_proc._examscan_log_fp = log_fp  # type: ignore[attr-defined]
            except Exception as exc:
                log_fp.close()
                self._server_state = "ERROR"
                self.append_supervisor_log(f"ERROR launching server: {exc}")
                self._enqueue("refresh_state", None)
                return

        self.append_supervisor_log(f"Starting OCR Server on {self.ui_url} (PID {self._worker_pid()})...")
        self._enqueue("refresh_state", None)

    def stop_server(self, force: bool = False, on_done: Optional[Callable[[], None]] = None) -> None:
        if not self._is_worker_alive():
            self._server_state = "STOPPED"
            self._active_jobs = 0
            self._enqueue("refresh_state", None)
            if on_done:
                on_done()
            return

        if self._active_jobs > 0 and not force and self.root is not None:
            try:
                import tkinter.messagebox as messagebox
                ok = messagebox.askyesno(
                    "Active OCR Jobs",
                    f"{self._active_jobs} OCR job(s) are currently processing.\nStop the server anyway?",
                    parent=self.root,
                )
                if not ok:
                    return
            except Exception:
                pass

        self._server_state = "STOPPING"
        self._enqueue("refresh_state", None)
        self.append_supervisor_log("Stopping OCR Server cleanly (draining jobs)...")

        def _do_stop() -> None:
            try:
                with self._worker_lock:
                    live_proc = self._worker_proc
                if live_proc is not None and live_proc.poll() is None:
                    self._query_json("/v2/jobs/drain-shutdown", method="POST", timeout=0.5)
                with self._worker_lock:
                    proc = self._worker_proc
                if proc is not None and proc.poll() is None:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    wait_budget = 1.5 if force else 5.0
                    deadline = time.monotonic() + wait_budget
                    while proc.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.05)
                    if proc.poll() is None:
                        try:
                            proc.kill()
                            proc.wait(timeout=1.5)
                        except Exception:
                            pass
                with self._worker_lock:
                    if self._worker_proc is not None:
                        fp = getattr(self._worker_proc, "_examscan_log_fp", None)
                        if fp:
                            try:
                                fp.close()
                            except Exception:
                                pass
                        self._worker_proc = None
                self._server_state = "STOPPED"
                self._active_jobs = 0
                self.append_supervisor_log("OCR Server stopped cleanly.")
                self._enqueue("refresh_state", None)
            finally:
                if on_done:
                    on_done()

        threading.Thread(target=_do_stop, daemon=True).start()

    def restart_server(self) -> None:
        if not self._is_worker_alive():
            self.start_server()
            return
        self.stop_server(force=False, on_done=lambda: self._enqueue("start_server", None))

    def _background_monitor_loop(self) -> None:
        while not self._stop_event.wait(0.45):
            # 0. Prioritize exit / update command file before slow HTTP polls
            if self.updater_mod is not None and not self._exiting:
                self._consume_command_file()
            if self._exiting or self._stop_event.is_set():
                return

            # 1. Tail log file incrementally
            try:
                if self.log_path.is_file():
                    size = self.log_path.stat().st_size
                    if size < self._log_file_pos:
                        self._log_file_pos = 0
                    if size > self._log_file_pos:
                        with open(self.log_path, "r", encoding="utf-8", errors="replace") as f:
                            f.seek(self._log_file_pos)
                            chunk = f.read()
                            self._log_file_pos = f.tell()
                        for ln in chunk.splitlines():
                            self._enqueue("log_line", ln)
            except Exception:
                pass

            # 2. Check worker state & health
            with self._worker_lock:
                proc = self._worker_proc
            if proc is None:
                if self._server_state not in ("STOPPED", "STOPPING", "ERROR"):
                    self._server_state = "STOPPED"
                    self._enqueue("refresh_state", None)
            elif proc.poll() is not None:
                rc = proc.returncode
                fp = getattr(proc, "_examscan_log_fp", None)
                if fp:
                    try:
                        fp.close()
                    except Exception:
                        pass
                with self._worker_lock:
                    self._worker_proc = None
                if self._server_state == "STOPPING":
                    self._server_state = "STOPPED"
                elif not self._exiting:
                    self._server_state = "ERROR" if rc not in (0, None) else "STOPPED"
                    if rc not in (0, None):
                        self.append_supervisor_log(f"ERROR: Server exited unexpectedly (code {rc}).")
                self._active_jobs = 0
                self._enqueue("refresh_state", None)
            elif not self._exiting:
                h = self._query_json("/health", timeout=0.9)
                if h and h.get("engine_name") == "v2":
                    was_starting = self._server_state != "RUNNING"
                    self._server_state = "RUNNING"
                    upd = self._query_json("/v2/system/update-status", timeout=0.9)
                    if upd:
                        self._active_jobs = int(upd.get("active_jobs", 0))
                    if was_starting:
                        self.append_supervisor_log(f"READY! Portal live at {self.ui_url}")
                        if self.auto_open_browser and not self._browser_opened_for_run:
                            self._browser_opened_for_run = True
                            webbrowser.open(self.ui_url)
                    self._enqueue("refresh_state", None)
                else:
                    if self._server_state != "STOPPING":
                        self._server_state = "STARTING"
                        self._enqueue("refresh_state", None)

            # 3. Poll cached update status
            if self.updater_mod is not None and not self._exiting:
                try:
                    st = self.updater_mod.load_status(self.version)
                    self._enqueue("update_status", st)
                except Exception:
                    pass

    def _consume_command_file(self) -> None:
        if self.updater_mod is None:
            return
        cmd_path = self.updater_mod.get_command_path()
        if not cmd_path.exists():
            return
        cmd = self.updater_mod._read_json(cmd_path, {})
        try:
            cmd_path.unlink(missing_ok=True)
        except Exception:
            pass

        action = str(cmd.get("action") or "").strip().lower()
        if action == "exit":
            self.append_supervisor_log("Exit requested from browser portal. Closing...")
            self._begin_exiting()
            return

        if action == "check":
            self.append_supervisor_log("Checking GitHub Releases for updates...")
            res = self.updater_mod.check_for_updates(current_version=self.version, force=True)
            self._enqueue("update_status", res)
            if self.tray_app is not None:
                if res.get("update_available"):
                    self.tray_app.show_balloon("ExamScan Update Available", f"Version {res.get('latest_version')} is ready.")
                elif res.get("download_state") == "offline":
                    self.tray_app.show_balloon("ExamScan Offline", "Could not reach GitHub Releases.")
                else:
                    self.tray_app.show_balloon("ExamScan Up to Date", f"You are running v{self.version}.")
            return

        if action == "install":
            self.trigger_update_install()

    def _initial_update_check_worker(self) -> None:
        if self.updater_mod is None:
            return
        if self._stop_event.wait(2.5):
            return
        try:
            res = self.updater_mod.check_for_updates(current_version=self.version, force=False)
            self._enqueue("update_status", res)
            if res.get("update_available"):
                self.append_supervisor_log(f"Update v{res.get('latest_version')} available for download.")
                if self.tray_app is not None:
                    self.tray_app.show_balloon(
                        "ExamScan Update Available",
                        f"Version {res.get('latest_version')} is ready in the Control Panel.",
                    )
        except Exception:
            pass

    def trigger_update_check(self) -> None:
        if self.updater_mod is None:
            return
        self.append_supervisor_log("Manual update check started...")
        def _run():
            res = self.updater_mod.check_for_updates(current_version=self.version, force=True)
            self._enqueue("update_status", res)
            if res.get("update_available"):
                self.append_supervisor_log(f"Found update v{res.get('latest_version')}.")
            elif res.get("download_state") == "offline":
                self.append_supervisor_log("WARNING: Update check skipped (offline / unreachable).")
            else:
                self.append_supervisor_log(f"ExamScan v{self.version} is up to date.")
        threading.Thread(target=_run, daemon=True).start()

    def trigger_update_install(self) -> None:
        if self.updater_mod is None or self._update_in_progress:
            return
        if self._active_jobs > 0:
            self.append_supervisor_log(f"WARNING: Cannot install update while {self._active_jobs} OCR job(s) are active.")
            return
        self._update_in_progress = True

        def _run():
            try:
                if self._is_worker_alive():
                    upd = self._query_json("/v2/system/update-status", timeout=2.0)
                    live_jobs = int((upd or {}).get("active_jobs", self._active_jobs))
                    if live_jobs > 0:
                        self._active_jobs = live_jobs
                        self.append_supervisor_log(f"WARNING: Cannot install update while {live_jobs} OCR job(s) are active.")
                        self._enqueue("refresh_state", None)
                        return

                status = self.updater_mod.check_for_updates(current_version=self.version, force=True)
                self._enqueue("update_status", status)
                if not status.get("installer_url"):
                    self.append_supervisor_log("No newer release installer URL found.")
                    return
                self.append_supervisor_log(f"Downloading {status.get('installer_filename')} & verifying SHA-256...")
                self._enqueue("update_status", {**status, "download_state": "downloading"})
                inst_path = self.updater_mod.download_and_verify_installer(status)
                self.append_supervisor_log("Installer verified. Stopping server to release locks...")

                # Stop --server child FIRST synchronously inside this worker thread (force=True skips off-thread Tk messagebox)
                if self._is_worker_alive():
                    done_ev = threading.Event()
                    self.stop_server(force=True, on_done=done_ev.set)
                    done_ev.wait(timeout=12.0)

                relaunch_exe = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else None
                self.updater_mod.trigger_safe_self_upgrade(
                    installer_path=inst_path,
                    api_base_url=self.api_base_url,
                    api_key=self.api_key,
                    expected_sha256=status.get("sha256"),
                    expected_size_bytes=status.get("size_bytes"),
                    pid=os.getpid(),
                    relaunch_exe=relaunch_exe,
                    request_stop_fn=lambda: self._enqueue("force_quit", None),
                )
            except Exception as exc:
                self.append_supervisor_log(f"ERROR installing update: {exc}")
                st = self.updater_mod.load_status(self.version)
                st.update({"download_state": "error", "error": str(exc)})
                self.updater_mod.save_status(st)
                self._enqueue("update_status", st)
            finally:
                self._update_in_progress = False

        threading.Thread(target=_run, daemon=True).start()

    def show_window(self) -> None:
        self._enqueue("show_window", None)

    def hide_to_tray(self) -> None:
        if self.root is not None:
            self.root.withdraw()
            if self.tray_app is not None and not self._shown_hide_balloon:
                self._shown_hide_balloon = True
                self.tray_app.show_balloon(
                    "ExamScan OCR",
                    "Control Panel minimized to tray. Double-click the tray icon to reopen.",
                )

    def _begin_exiting(self) -> None:
        if self._exiting:
            return
        self._exiting = True
        self._stop_event.set()
        self._enqueue("begin_exit_ui", None)
        if self.tray_app is not None:
            try:
                self.tray_app.stop()
            except Exception:
                pass
        self.stop_server(force=True, on_done=lambda: self._enqueue("force_quit", None))

        def _force_quit_watchdog() -> None:
            time.sleep(2.5)
            self._enqueue("force_quit", None)

        threading.Thread(target=_force_quit_watchdog, name="ExamScanExitWatchdog", daemon=True).start()

    def request_exit(self, force: bool = False, from_tray: bool = False) -> None:
        if self._exiting:
            return
        if self._active_jobs > 0 and not force and self.root is not None:
            import tkinter.messagebox as messagebox
            try:
                if str(self.root.state()) == "withdrawn":
                    self.root.deiconify()
                    self.root.lift()
                    self.root.focus_force()
            except Exception:
                pass
            ok = messagebox.askyesno(
                "Confirm Exit — Active OCR Jobs",
                f"{self._active_jobs} OCR job(s) are currently running.\nExit ExamScan Desktop anyway?",
                parent=self.root,
            )
            if not ok:
                return
        elif not force and not from_tray and self.root is not None:
            import tkinter.messagebox as messagebox
            try:
                if str(self.root.state()) == "withdrawn":
                    self.root.deiconify()
                    self.root.lift()
                    self.root.focus_force()
            except Exception:
                pass
            ok = messagebox.askyesno(
                "Exit ExamScan Desktop",
                "Stop the local OCR server and close ExamScan Control Panel completely?",
                parent=self.root,
            )
            if not ok:
                return

        self._begin_exiting()

    def _start_tray(self) -> None:
        if self.tray_cls is None:
            return
        def _status_text() -> str:
            return f"ExamScan OCR v{self.version} is {self._server_state} ({self.ui_url})"

        def _update_label() -> Optional[str]:
            if self.updater_mod is None:
                return None
            st = self.updater_mod.load_status(self.version)
            if st.get("update_available") and st.get("latest_version"):
                return f"Install Update v{st['latest_version']}..."
            return None

        self.tray_app = self.tray_cls(
            ui_url=self.ui_url,
            port=self.port,
            icon_path=self.icon_path,
            log_path=self.log_path,
            status_fn=_status_text,
            on_stop=lambda: self._enqueue("tray_exit", None),
            on_check_updates=self.trigger_update_check,
            on_install_update=self.trigger_update_install,
            update_label_fn=_update_label,
            on_show_panel=self.show_window,
        )
        self.tray_app.start()

    def run(self) -> None:
        try:
            if os.name == "nt":
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass

        import tkinter as tk
        from tkinter import messagebox, ttk
        from tkinter.scrolledtext import ScrolledText

        root = tk.Tk()
        self.root = root
        root.title(PANEL_WINDOW_TITLE)
        root.geometry("680x500")
        root.minsize(580, 420)
        root.configure(bg="#f8fafc")

        if self.icon_path and self.icon_path.is_file():
            try:
                root.iconbitmap(str(self.icon_path))
            except Exception:
                pass

        # Styles
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass

        # 1. Header Bar
        header = tk.Frame(root, bg="#0f172a", padx=14, pady=10)
        header.pack(fill="x")
        tk.Label(
            header, text="ExamScan OCR Control Panel", bg="#0f172a", fg="#ffffff",
            font=("Segoe UI", 12, "bold"),
        ).pack(side="left")
        tk.Label(
            header, text=f"v{self.version}", bg="#334155", fg="#e2e8f0",
            font=("Consolas", 9, "bold"), padx=7, pady=2,
        ).pack(side="left", padx=(8, 0))
        self.lbl_header_update = tk.Label(
            header, text="Up to date", bg="#1e293b", fg="#cbd5e1",
            font=("Segoe UI", 8, "bold"), padx=8, pady=2,
        )
        self.lbl_header_update.pack(side="right")

        main = tk.Frame(root, bg="#f8fafc", padx=12, pady=10)
        main.pack(fill="both", expand=True)

        # 2. Service Module Card (XAMPP-style module row)
        svc_card = tk.Frame(main, bg="#ffffff", highlightbackground="#cbd5e1", highlightthickness=1, padx=12, pady=10)
        svc_card.pack(fill="x", pady=(0, 8))

        svc_top = tk.Frame(svc_card, bg="#ffffff")
        svc_top.pack(fill="x")
        tk.Label(svc_top, text="ExamScan OCR Server", bg="#ffffff", fg="#0f172a", font=("Segoe UI", 10, "bold")).pack(side="left")
        self.lbl_status_pill = tk.Label(
            svc_top, text="STOPPED", bg="#e2e8f0", fg="#334155",
            font=("Consolas", 9, "bold"), padx=9, pady=2,
        )
        self.lbl_status_pill.pack(side="left", padx=(10, 0))

        self.var_auto_browser = tk.BooleanVar(value=bool(self.auto_open_browser))
        tk.Checkbutton(
            svc_top, text="Open browser on Start", variable=self.var_auto_browser,
            bg="#ffffff", fg="#475569", selectcolor="#ffffff", activebackground="#ffffff",
            command=lambda: setattr(self, "auto_open_browser", bool(self.var_auto_browser.get())),
            font=("Segoe UI", 8),
        ).pack(side="right")

        svc_meta = tk.Frame(svc_card, bg="#ffffff")
        svc_meta.pack(fill="x", pady=(6, 8))
        tk.Label(svc_meta, text="Portal URL:", bg="#ffffff", fg="#64748b", font=("Segoe UI", 8)).pack(side="left")
        self.lbl_url_link = tk.Label(
            svc_meta, text=self.ui_url, bg="#ffffff", fg="#4338ca",
            font=("Consolas", 9, "underline"), cursor="hand2",
        )
        self.lbl_url_link.pack(side="left", padx=(4, 14))
        self.lbl_url_link.bind("<Button-1>", lambda _e: webbrowser.open(self.ui_url) if self._server_state == "RUNNING" else None)

        self.lbl_pid = tk.Label(svc_meta, text="PID: --", bg="#ffffff", fg="#475569", font=("Consolas", 9))
        self.lbl_pid.pack(side="left", padx=(0, 14))
        self.lbl_jobs = tk.Label(svc_meta, text="Active Jobs: 0", bg="#ffffff", fg="#475569", font=("Consolas", 9))
        self.lbl_jobs.pack(side="left")

        svc_btns = tk.Frame(svc_card, bg="#ffffff")
        svc_btns.pack(fill="x")
        self.btn_start_stop = ttk.Button(svc_btns, text="Start", width=11, command=self._on_toggle_start_stop)
        self.btn_start_stop.pack(side="left", padx=(0, 6))
        self.btn_restart = ttk.Button(svc_btns, text="Restart", width=10, command=self.restart_server)
        self.btn_restart.pack(side="left", padx=(0, 6))
        self.btn_open_portal = ttk.Button(svc_btns, text="Open Portal", width=13, command=lambda: webbrowser.open(self.ui_url))
        self.btn_open_portal.pack(side="left", padx=(0, 6))
        self.btn_logs_folder = ttk.Button(svc_btns, text="Logs Folder", width=12, command=self._open_logs_folder)
        self.btn_logs_folder.pack(side="left")

        # 3. Auto-Update Section
        upd_card = tk.Frame(main, bg="#ffffff", highlightbackground="#cbd5e1", highlightthickness=1, padx=12, pady=8)
        upd_card.pack(fill="x", pady=(0, 8))
        self.lbl_update_msg = tk.Label(
            upd_card, text=f"Running latest version (v{self.version})",
            bg="#ffffff", fg="#334155", font=("Segoe UI", 9),
        )
        self.lbl_update_msg.pack(side="left")
        upd_btns = tk.Frame(upd_card, bg="#ffffff")
        upd_btns.pack(side="right")
        self.btn_check_upd = ttk.Button(upd_btns, text="Check Updates", command=self.trigger_update_check)
        self.btn_check_upd.pack(side="left", padx=(0, 5))
        self.btn_rel_notes = ttk.Button(upd_btns, text="Release Notes", command=self._show_release_notes_dialog)
        self.btn_rel_notes.pack(side="left", padx=(0, 5))
        self.btn_install_upd = ttk.Button(upd_btns, text="Update Now", command=self.trigger_update_install)
        self.btn_install_upd.pack(side="left")
        self.btn_install_upd.state(["disabled"])

        # 4. Live Server Log Console
        log_hdr = tk.Frame(main, bg="#f8fafc")
        log_hdr.pack(fill="x", pady=(0, 3))
        tk.Label(log_hdr, text="Live Server Console (desktop_server.log)", bg="#f8fafc", fg="#334155", font=("Segoe UI", 9, "bold")).pack(side="left")
        self.var_autoscroll = tk.BooleanVar(value=True)
        tk.Checkbutton(
            log_hdr, text="Auto-scroll", variable=self.var_autoscroll,
            bg="#f8fafc", fg="#475569", font=("Segoe UI", 8),
        ).pack(side="right", padx=(6, 0))
        ttk.Button(log_hdr, text="Open Full Log", command=self._open_full_log).pack(side="right", padx=(4, 0))
        ttk.Button(log_hdr, text="Clear View", command=self._clear_log_view).pack(side="right")

        self.txt_logs = ScrolledText(
            main, height=11, bg="#0f172a", fg="#e2e8f0", insertbackground="#e2e8f0",
            font=("Consolas", 9), relief="flat", wrap="word", state="disabled",
        )
        self.txt_logs.pack(fill="both", expand=True)
        self.txt_logs.tag_configure("ok", foreground="#34d399")
        self.txt_logs.tag_configure("warn", foreground="#fbbf24")
        self.txt_logs.tag_configure("err", foreground="#f87171")
        self.txt_logs.tag_configure("info", foreground="#cbd5e1")

        for line in tail_log_lines(self.log_path, max_lines=200):
            self._append_log_widget(line)
        try:
            self._log_file_pos = self.log_path.stat().st_size if self.log_path.is_file() else 0
        except Exception:
            self._log_file_pos = 0

        # 5. Bottom Footer
        footer = tk.Frame(root, bg="#f1f5f9", padx=12, pady=8)
        footer.pack(fill="x")
        tk.Label(
            footer, text=f"DB: {self.db_path}", bg="#f1f5f9", fg="#64748b",
            font=("Consolas", 8),
        ).pack(side="left")
        ttk.Button(footer, text="Exit App", command=lambda: self.request_exit(force=False)).pack(side="right")
        hide_label = "Hide to Tray" if self.tray_cls is not None else "Hide Window"
        ttk.Button(footer, text=hide_label, command=self.hide_to_tray).pack(side="right", padx=(0, 6))

        # Per User Preference A1: [X] prompts and exits completely
        root.protocol("WM_DELETE_WINDOW", lambda: self.request_exit(force=False))
        if sys.platform == "darwin":
            try:
                root.createcommand("::tk::mac::Quit", lambda: self.request_exit(force=False))
                root.createcommand("::tk::mac::ReopenApplication", self.show_window)
            except Exception:
                pass

        if self.start_minimized:
            root.withdraw()

        self._start_tray()
        threading.Thread(target=self._background_monitor_loop, name="ExamScanSupervisor", daemon=True).start()
        threading.Thread(target=self._initial_update_check_worker, name="ExamScanUpdInit", daemon=True).start()

        if self.auto_start:
            self.start_server()
        self._refresh_widgets()

        ui_loop_active = True

        def _drain_ui_queue() -> None:
            nonlocal ui_loop_active
            processed = 0
            while processed < 60:
                try:
                    kind, payload = self._ui_queue.get_nowait()
                except queue.Empty:
                    break
                processed += 1
                if kind == "log_line":
                    if not self._exiting:
                        self._append_log_widget(str(payload))
                elif kind == "refresh_state":
                    if not self._exiting:
                        self._refresh_widgets()
                elif kind == "update_status":
                    if not self._exiting:
                        self._latest_update_status = payload or {}
                        self._refresh_update_widgets()
                elif kind == "start_server":
                    if not self._exiting:
                        self.start_server()
                elif kind == "show_window":
                    if not self._exiting:
                        root.deiconify()
                        root.lift()
                        root.focus_force()
                elif kind == "tray_exit":
                    self.request_exit(force=False, from_tray=True)
                elif kind == "begin_exit_ui":
                    try:
                        root.withdraw()
                    except Exception:
                        pass
                elif kind == "force_quit":
                    ui_loop_active = False
                    self._exiting = True
                    self._stop_event.set()
                    if self.tray_app is not None:
                        try:
                            self.tray_app.stop()
                        except Exception:
                            pass
                    try:
                        root.withdraw()
                    except Exception:
                        pass
                    try:
                        root.quit()
                    except Exception:
                        pass
                    return
            if ui_loop_active:
                root.after(40 if self._exiting else 150, _drain_ui_queue)

        root.after(150, _drain_ui_queue)
        try:
            root.mainloop()
        finally:
            ui_loop_active = False
            self._exiting = True
            self._stop_event.set()
            with self._worker_lock:
                proc = self._worker_proc
                self._worker_proc = None
            if proc is not None:
                if proc.poll() is None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=1.5)
                    except Exception:
                        try:
                            proc.kill()
                            proc.wait(timeout=1.0)
                        except Exception:
                            pass
                fp = getattr(proc, "_examscan_log_fp", None)
                if fp:
                    try:
                        fp.close()
                    except Exception:
                        pass
            if self.tray_app is not None:
                try:
                    self.tray_app.stop()
                except Exception:
                    pass
            try:
                root.destroy()
            except Exception:
                pass

    def _on_toggle_start_stop(self) -> None:
        if self._server_state in ("RUNNING", "STARTING"):
            self.stop_server(force=False)
        else:
            self.start_server()

    def _is_win_os(self) -> bool:
        return os.name == "nt"

    def _open_path_in_os(self, target: Path) -> None:
        if self._is_win_os():
            os.startfile(str(target))
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(target)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.Popen(["xdg-open", str(target)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _open_logs_folder(self) -> None:
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self._open_path_in_os(self.log_path.parent)
        except Exception:
            pass

    def _open_full_log(self) -> None:
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            if not self.log_path.exists():
                self.log_path.write_text("", encoding="utf-8")
            self._open_path_in_os(self.log_path)
        except Exception:
            pass

    def _clear_log_view(self) -> None:
        if not hasattr(self, "txt_logs"):
            return
        self.txt_logs.configure(state="normal")
        self.txt_logs.delete("1.0", "end")
        self.txt_logs.configure(state="disabled")

    def _append_log_widget(self, line: str) -> None:
        if not hasattr(self, "txt_logs"):
            return
        tag = classify_log_line(line)
        self.txt_logs.configure(state="normal")
        self.txt_logs.insert("end", line + "\n", tag)
        # Cap buffer at 500 lines
        line_count = int(self.txt_logs.index("end-1c").split(".")[0])
        if line_count > 500:
            self.txt_logs.delete("1.0", f"{line_count - 500}.0")
        if hasattr(self, "var_autoscroll") and self.var_autoscroll.get():
            self.txt_logs.see("end")
        self.txt_logs.configure(state="disabled")

    def _refresh_widgets(self) -> None:
        if not hasattr(self, "lbl_status_pill"):
            return
        st = self._server_state
        palette = {
            "STOPPED": ("STOPPED", "#e2e8f0", "#334155"),
            "STARTING": ("STARTING (Loading AI Models...)", "#fef3c7", "#92400e"),
            "RUNNING": ("RUNNING", "#d1fae5", "#047857"),
            "STOPPING": ("STOPPING...", "#fee2e2", "#b91c1c"),
            "ERROR": ("ERROR", "#fee2e2", "#b91c1c"),
        }
        txt, bg, fg = palette.get(st, palette["STOPPED"])
        self.lbl_status_pill.configure(text=txt, bg=bg, fg=fg)
        self.lbl_url_link.configure(text=self.ui_url)
        pid = self._worker_pid()
        self.lbl_pid.configure(text=f"PID: {pid if pid else '--'}")
        self.lbl_jobs.configure(text=f"Active Jobs: {self._active_jobs}")

        is_live = st in ("RUNNING", "STARTING")
        self.btn_start_stop.configure(text="Stop" if is_live else "Start")
        if st == "RUNNING":
            self.btn_open_portal.state(["!disabled"])
        else:
            self.btn_open_portal.state(["disabled"])
        self._refresh_update_widgets()

    def _refresh_update_widgets(self) -> None:
        if not hasattr(self, "lbl_header_update"):
            return
        st = self._latest_update_status
        badge_txt, body_txt = format_update_summary(st, self.version)
        self.lbl_header_update.configure(text=badge_txt)
        self.lbl_update_msg.configure(text=body_txt)

        avail = bool(st.get("update_available"))
        dl_state = str(st.get("download_state") or "idle")
        busy = dl_state in ("downloading", "installing")
        if not avail or busy or self._active_jobs > 0:
            self.btn_install_upd.configure(text="Finish Jobs First" if (avail and self._active_jobs > 0) else "Update Now")
            self.btn_install_upd.state(["disabled"])
        else:
            self.btn_install_upd.configure(text="Update Now")
            self.btn_install_upd.state(["!disabled"])

    def _show_release_notes_dialog(self) -> None:
        import tkinter as tk
        from tkinter import ttk
        from tkinter.scrolledtext import ScrolledText

        if self.root is None:
            return
        st = self._latest_update_status or {}
        ver = st.get("latest_version") or self.version
        notes = st.get("release_notes") or ["No remote release notes fetched yet. Click 'Check Updates' when online."]

        win = tk.Toplevel(self.root)
        win.title(f"ExamScan Release Notes — v{ver}")
        win.geometry("480x320")
        win.transient(self.root)
        txt = ScrolledText(win, font=("Segoe UI", 9), wrap="word", padx=10, pady=10)
        txt.pack(fill="both", expand=True, padx=10, pady=10)
        txt.insert("1.0", f"Version v{ver}\n\n" + "\n".join(f"• {n}" for n in notes))
        txt.configure(state="disabled")
        ttk.Button(win, text="Close", command=win.destroy).pack(pady=(0, 10))

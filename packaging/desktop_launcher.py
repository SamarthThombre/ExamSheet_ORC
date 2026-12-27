"""Desktop launcher for ExamScan OCR v2 (PyInstaller --onedir entrypoint)."""

from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Mapping, Optional, Sequence


def _build_loading_html(ui_url: str, health_url: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Starting ExamScan OCR...</title>
  <style>
    body {{
      margin: 0;
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      background: #f8fafc;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      color: #0f172a;
    }}
    .card {{
      background: #ffffff;
      border: 1px solid #e2e8f0;
      border-radius: 14px;
      padding: 2rem 2.25rem;
      max-width: 440px;
      width: 90%;
      text-align: center;
      box-shadow: 0 10px 25px rgba(15, 23, 42, 0.08);
    }}
    .spinner {{
      width: 44px;
      height: 44px;
      margin: 0 auto 1.25rem;
      border: 4px solid #dbeafe;
      border-top-color: #2563eb;
      border-radius: 50%;
      animation: spin 0.9s linear infinite;
    }}
    @keyframes spin {{ to {{ transform: rotate(360deg); }} }}
    h1 {{ font-size: 1.2rem; margin: 0 0 0.5rem; }}
    p {{ font-size: 0.9rem; color: #475569; margin: 0 0 1rem; line-height: 1.5; }}
    .status {{
      display: inline-block;
      background: #eff6ff;
      color: #1d4ed8;
      border: 1px solid #bfdbfe;
      border-radius: 999px;
      padding: 0.35rem 0.9rem;
      font-size: 0.82rem;
      font-weight: 600;
      font-family: Consolas, monospace;
    }}
  </style>
</head>
<body>
  <div class="card">
    <div class="spinner"></div>
    <h1>Starting ExamScan OCR</h1>
    <p>Loading local AI / OCR models and database. First launch in a VM may take 20–45 seconds &mdash; this page will open automatically once ready.</p>
    <div class="status" id="statusText">Initializing server (0s)...</div>
  </div>
  <script>
    const uiUrl = {json.dumps(ui_url)};
    const healthUrl = {json.dumps(health_url)};
    const startMs = Date.now();
    const statusEl = document.getElementById('statusText');

    async function poll() {{
      const elapsed = Math.floor((Date.now() - startMs) / 1000);
      try {{
        const resp = await fetch(healthUrl, {{ cache: 'no-store' }});
        if (resp.ok) {{
          const data = await resp.json();
          if (data && data.engine_name === 'v2') {{
            statusEl.textContent = 'Ready! Opening portal...';
            window.location.replace(uiUrl);
            return;
          }}
        }}
      }} catch (e) {{}}
      statusEl.textContent = 'Loading OCR engine (' + elapsed + 's)...';
      setTimeout(poll, 600);
    }}
    poll();
  </script>
</body>
</html>
"""


def _write_and_open_loading_page(ui_url: str, health_url: str, port: int) -> None:
    try:
        splash_path = Path(tempfile.gettempdir()) / f"examscan_loading_{port}.html"
        splash_path.write_text(_build_loading_html(ui_url, health_url), encoding="utf-8")
        webbrowser.open(splash_path.as_uri())
    except Exception:
        pass


def _is_port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def _is_examscan_health(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/health", timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8"))
            return isinstance(data, dict) and data.get("engine_name") == "v2"
    except Exception:
        return False


def _find_port_or_running_instance(host: str, base_port: int, span: int = 11) -> tuple[bool, int]:
    """
    Returns (already_running_examscan, selected_port).
    If ExamScan v2 is already running in [base_port, base_port + span), returns (True, that_port).
    Otherwise returns (False, first_free_port).
    """
    for port in range(base_port, base_port + span):
        if _is_port_open(host, port):
            if _is_examscan_health(host, port):
                return True, port
    for port in range(base_port, base_port + span):
        if not _is_port_open(host, port):
            return False, port
    return False, base_port


def _wait_and_log_ready(ui_url: str, health_url: str, timeout_sec: float = 120.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=1.0) as resp:
                if resp.status == 200:
                    print(f"[4/4] Ready! ExamScan OCR Portal live at {ui_url}", flush=True)
                    return
        except Exception:
            pass
        time.sleep(0.5)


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


def _get_desktop_log_path() -> Path:
    log_dir = get_state_dir() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir / "desktop_server.log"


def _configure_headless_stdio(log_path: Path) -> None:
    """Ensures sys.stdout/sys.stderr are valid writable streams when console=False."""
    try:
        if log_path.exists() and log_path.stat().st_size > 5 * 1024 * 1024:
            log_path.write_text("", encoding="utf-8")
    except Exception:
        pass
    if sys.stdout is None or sys.stderr is None:
        log_fp = open(log_path, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_fp
        if sys.stderr is None:
            sys.stderr = log_fp


def _load_packaging_module(module_name: str, filename: str):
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


def _load_tray_cls():
    mod = _load_packaging_module("examscan_win_tray", "win_tray.py")
    return getattr(mod, "WindowsTrayApp", None) if mod is not None else None


def _load_updater_mod():
    return _load_packaging_module("examscan_updater", "updater.py")


def _load_control_panel_mod():
    return _load_packaging_module("examscan_control_panel", "control_panel.py")


def parse_launch_args(
    argv: Optional[Sequence[str]] = None,
    env: Optional[Mapping[str, str]] = None,
) -> tuple[str, argparse.Namespace]:
    """
    Determines launch mode ('gui' vs 'server') and parsed CLI options.
    Falls back cleanly to 'server' when --server, EXAMSCAN_NO_GUI=1, or EXAMSCAN_NO_TRAY=1.
    """
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--server", action="store_true")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--no-tray", action="store_true")
    parser.add_argument("--no-autostart", action="store_true")
    parser.add_argument("--minimized", action="store_true")
    parser.add_argument("--supervised", action="store_true")
    opts, _ = parser.parse_known_args(list(argv) if argv is not None else None)

    e = env if env is not None else os.environ
    no_gui_env = str(e.get("EXAMSCAN_NO_GUI", "")).lower() in {"1", "true", "yes"}
    no_tray_env = str(e.get("EXAMSCAN_NO_TRAY", "")).lower() in {"1", "true", "yes"}
    mode = "server" if (opts.server or no_gui_env or no_tray_env) else "gui"
    return mode, opts


def main(argv: Optional[Sequence[str]] = None) -> None:
    multiprocessing.freeze_support()

    log_path = _get_desktop_log_path()
    _configure_headless_stdio(log_path)

    # Ensure working directory is writable (macOS .app bundle Contents/MacOS is read-only)
    if getattr(sys, "frozen", False):
        if sys.platform == "darwin":
            os.chdir(get_state_dir())
        else:
            exe_dir = Path(sys.executable).resolve().parent
            os.chdir(exe_dir)

    mode, opts = parse_launch_args(argv=argv)

    # Production desktop defaults (only set if caller hasn't overridden them)
    os.environ.setdefault("ENABLE_UI", "true")
    os.environ.setdefault("ENABLE_PAGE_LOCALISER", "false")
    os.environ.setdefault("HOST", "127.0.0.1")
    os.environ.setdefault("PORT", "8000")

    host = opts.host or os.environ["HOST"]
    base_port = int(opts.port) if opts.port else int(os.environ["PORT"])
    os.environ["HOST"] = host
    os.environ["PORT"] = str(base_port)

    no_browser = bool(opts.no_browser) or (
        os.environ.get("EXAMSCAN_NO_BROWSER", "").lower() in {"1", "true", "yes"}
    )
    if opts.no_tray:
        os.environ["EXAMSCAN_NO_TRAY"] = "1"

    if mode == "gui":
        cp_mod = _load_control_panel_mod()
        if cp_mod is not None:
            acquired, mutex_handle = cp_mod.acquire_single_instance_mutex()
            if not acquired:
                cp_mod.focus_existing_panel()
                already, running_port = _find_port_or_running_instance(host, base_port, span=11)
                if already and not no_browser:
                    webbrowser.open(f"http://{host}:{running_port}/ui/")
                return
            try:
                panel = cp_mod.ExamScanControlPanel(
                    host=host,
                    base_port=base_port,
                    log_path=log_path,
                    auto_start=not bool(opts.no_autostart),
                    auto_open_browser=not no_browser,
                    start_minimized=bool(opts.minimized),
                )
                panel.run()
            finally:
                cp_mod.release_single_instance_mutex(mutex_handle)
            return

    print("[1/4] Starting ExamScan OCR Desktop...", flush=True)

    already_running, port = _find_port_or_running_instance(host, base_port, span=11)
    ui_url = f"http://{host}:{port}/ui/"
    health_url = f"http://{host}:{port}/health"

    # Idempotent launch: if ExamScan is already running, just open the UI and exit
    if already_running:
        print(f"ExamScan OCR is already running on port {port}. Opening {ui_url}...", flush=True)
        if not no_browser:
            webbrowser.open(ui_url)
        return

    os.environ["PORT"] = str(port)
    if not no_browser:
        print(f"[2/4] Opening startup splash screen for {ui_url}...", flush=True)
        _write_and_open_loading_page(ui_url, health_url, port)
    else:
        print(f"[2/4] Headless mode: splash browser skipped for {ui_url}", flush=True)

    threading.Thread(
        target=_wait_and_log_ready,
        args=(ui_url, health_url),
        daemon=True,
    ).start()

    print("[3/4] Loading FastAPI & ONNX Runtime models (first cold start takes ~20-45s)...", flush=True)
    import uvicorn
    from app.main import app
    from app.config import settings

    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=host,
            port=port,
            log_level="info",
            use_colors=bool(sys.stderr and getattr(sys.stderr, "isatty", lambda: False)()),
        )
    )

    api_base_url = f"http://{host}:{port}"
    api_key = os.environ.get("ADMIN_API_KEY", "ep_admin_master_secret_key_deploy2")
    updater_mod = _load_updater_mod()
    stop_event = threading.Event()
    tray_app = None

    def _request_stop(drain_http: bool = True) -> None:
        stop_event.set()
        server.should_exit = True

        def _force_exit_watchdog() -> None:
            time.sleep(0.6)
            os._exit(0)

        threading.Thread(target=_force_exit_watchdog, daemon=True).start()

        if tray_app is not None:
            try:
                tray_app.stop()
            except Exception:
                pass

        if drain_http:
            def _bg_drain() -> None:
                try:
                    req = urllib.request.Request(
                        f"{api_base_url}/v2/jobs/drain-shutdown",
                        method="POST",
                        headers={"X-API-Key": api_key},
                    )
                    urllib.request.urlopen(req, timeout=1.0).close()
                except Exception:
                    pass

            threading.Thread(target=_bg_drain, daemon=True).start()

    # /v2/system/exit already initiated shutdown on the event loop; avoid blocking it with self-HTTP calls
    app.state.request_shutdown_fn = lambda: _request_stop(drain_http=False)

    def _notify_user(title: str, msg: str) -> None:
        if tray_app is not None:
            tray_app.show_balloon(title, msg)

    def _relaunch_path():
        if getattr(sys, "frozen", False):
            return Path(sys.executable).resolve()
        return None

    def _update_worker_loop() -> None:
        if updater_mod is None:
            return
        # Short delay so ONNX warmup completes before background update check
        if stop_event.wait(3.0):
            return
        try:
            res = updater_mod.check_for_updates(current_version=settings.APP_VERSION, force=False)
            if res.get("update_available") and tray_app is not None:
                tray_app.show_balloon(
                    "ExamScan Update Available",
                    f"Version {res.get('latest_version')} is ready. Open the portal or tray menu to update.",
                )
        except Exception:
            pass

        while not stop_event.wait(1.0):
            try:
                updater_mod.process_pending_update_command(
                    current_version=settings.APP_VERSION,
                    api_base_url=api_base_url,
                    api_key=api_key,
                    relaunch_exe=_relaunch_path(),
                    request_stop_fn=_request_stop,
                    notify_fn=_notify_user,
                )
            except Exception:
                pass

    if os.environ.get("EXAMSCAN_NO_TRAY", "").lower() not in {"1", "true", "yes"}:
        tray_cls = _load_tray_cls()
        if tray_cls is not None:
            bundle_root = Path(getattr(sys, "_MEIPASS", str(Path(__file__).resolve().parent.parent)))
            icon_path = bundle_root / "packaging" / "examscan.ico"
            if not icon_path.is_file():
                icon_path = Path(__file__).resolve().parent / "examscan.ico"

            def _query_status() -> str:
                try:
                    with urllib.request.urlopen(health_url, timeout=1.5) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                        ver = data.get("version", "?")
                        return f"ExamScan OCR v{ver} is RUNNING on {ui_url}"
                except Exception:
                    return f"ExamScan OCR is starting or busy on {ui_url}..."

            def _update_label():
                if updater_mod is None:
                    return None
                st = updater_mod.load_status(settings.APP_VERSION)
                if st.get("update_available") and st.get("latest_version"):
                    return f"Install Update v{st['latest_version']}..."
                return None

            def _check_updates_now() -> None:
                if updater_mod is None:
                    return
                res = updater_mod.check_for_updates(current_version=settings.APP_VERSION, force=True)
                if res.get("update_available"):
                    _notify_user("ExamScan Update Available", f"Version {res.get('latest_version')} is available.")
                    if not no_browser:
                        webbrowser.open(ui_url)
                elif res.get("download_state") == "offline":
                    _notify_user("ExamScan Update Check", "Offline — could not reach GitHub Releases.")
                else:
                    _notify_user("ExamScan Up to Date", f"You are running v{settings.APP_VERSION}.")

            def _install_update_now() -> None:
                if updater_mod is None:
                    return
                try:
                    updater_mod._write_json(
                        updater_mod.get_command_path(),
                        {"action": "install", "api_base_url": api_base_url},
                    )
                except Exception:
                    pass

            tray_app = tray_cls(
                ui_url=ui_url,
                port=port,
                icon_path=icon_path,
                log_path=log_path,
                status_fn=_query_status,
                on_stop=_request_stop,
                on_check_updates=_check_updates_now,
                on_install_update=_install_update_now,
                update_label_fn=_update_label,
            )
            tray_app.start()

    is_supervised = bool(getattr(opts, "supervised", False)) or (
        os.environ.get("EXAMSCAN_SUPERVISED", "").lower() in {"1", "true", "yes"}
    )
    if updater_mod is not None and not is_supervised:
        threading.Thread(target=_update_worker_loop, name="ExamScanUpdater", daemon=True).start()

    try:
        server.run()
    finally:
        stop_event.set()
        if tray_app is not None:
            tray_app.stop()


if __name__ == "__main__":
    main()

"""Desktop launcher for ExamScan OCR v2 (PyInstaller --onedir entrypoint)."""

from __future__ import annotations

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


def _get_desktop_log_path() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    log_dir = Path(local_app_data) / "ExamScan" / "logs"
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


def _load_tray_cls():
    try:
        from packaging.win_tray import WindowsTrayApp
        return WindowsTrayApp
    except Exception:
        import importlib.util
        tray_file = Path(__file__).resolve().parent / "win_tray.py"
        if not tray_file.is_file():
            return None
        spec = importlib.util.spec_from_file_location("examscan_win_tray", tray_file)
        if spec and spec.loader:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return getattr(mod, "WindowsTrayApp", None)
    return None


def main() -> None:
    multiprocessing.freeze_support()

    log_path = _get_desktop_log_path()
    _configure_headless_stdio(log_path)

    print("[1/4] Starting ExamScan OCR Desktop...", flush=True)

    # Ensure working directory is writable for logs/db when installed under Program Files or LocalAppData
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        os.chdir(exe_dir)

    # Production desktop defaults (only set if caller hasn't overridden them)
    os.environ.setdefault("ENABLE_UI", "true")
    os.environ.setdefault("ENABLE_PAGE_LOCALISER", "false")
    os.environ.setdefault("HOST", "127.0.0.1")
    os.environ.setdefault("PORT", "8000")

    host = os.environ["HOST"]
    base_port = int(os.environ["PORT"])

    already_running, port = _find_port_or_running_instance(host, base_port, span=11)
    ui_url = f"http://{host}:{port}/ui/"
    health_url = f"http://{host}:{port}/health"

    # Idempotent launch: if ExamScan is already running, just open the UI and exit
    if already_running:
        print(f"ExamScan OCR is already running on port {port}. Opening {ui_url}...", flush=True)
        webbrowser.open(ui_url)
        return

    os.environ["PORT"] = str(port)
    print(f"[2/4] Opening startup splash screen for {ui_url}...", flush=True)
    _write_and_open_loading_page(ui_url, health_url, port)

    threading.Thread(
        target=_wait_and_log_ready,
        args=(ui_url, health_url),
        daemon=True,
    ).start()

    print("[3/4] Loading FastAPI & ONNX Runtime models (first cold start takes ~20-45s)...", flush=True)
    import uvicorn
    from app.main import app

    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=host,
            port=port,
            log_level="info",
            use_colors=bool(sys.stderr and getattr(sys.stderr, "isatty", lambda: False)()),
        )
    )

    tray_app = None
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

            def _request_stop() -> None:
                try:
                    req = urllib.request.Request(
                        f"http://{host}:{port}/v2/jobs/drain-shutdown",
                        method="POST",
                        headers={"X-API-Key": os.environ.get("ADMIN_API_KEY", "ep_admin_master_secret_key_deploy2")},
                    )
                    urllib.request.urlopen(req, timeout=2.0).close()
                except Exception:
                    pass
                server.should_exit = True

            tray_app = tray_cls(
                ui_url=ui_url,
                port=port,
                icon_path=icon_path,
                log_path=log_path,
                status_fn=_query_status,
                on_stop=_request_stop,
            )
            tray_app.start()

    try:
        server.run()
    finally:
        if tray_app is not None:
            tray_app.stop()


if __name__ == "__main__":
    main()

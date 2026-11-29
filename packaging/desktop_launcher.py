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


def main() -> None:
    multiprocessing.freeze_support()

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

    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()

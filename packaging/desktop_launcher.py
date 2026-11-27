"""Desktop launcher for ExamScan OCR v2 (PyInstaller --onedir entrypoint)."""

from __future__ import annotations

import multiprocessing
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path


def _is_port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def _open_browser_when_ready(url: str, health_url: str, timeout_sec: float = 20.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=1.0) as resp:
                if resp.status == 200:
                    webbrowser.open(url)
                    return
        except Exception:
            pass
        time.sleep(0.4)
    # Fallback: open UI anyway after timeout so user sees status
    webbrowser.open(url)


def main() -> None:
    multiprocessing.freeze_support()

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
    port = int(os.environ["PORT"])
    ui_url = f"http://{host}:{port}/ui/"
    health_url = f"http://{host}:{port}/health"

    # Idempotent launch: if server is already running, just open the UI and exit
    if _is_port_open(host, port):
        webbrowser.open(ui_url)
        return

    threading.Thread(
        target=_open_browser_when_ready,
        args=(ui_url, health_url),
        daemon=True,
    ).start()

    import uvicorn
    from app.main import app

    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()

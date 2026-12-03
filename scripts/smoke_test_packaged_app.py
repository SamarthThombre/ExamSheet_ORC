"""
scripts/smoke_test_packaged_app.py:
Cross-platform Layer 2 packaged binary end-to-end smoke & evaluation suite.
Runs against Windows `dist/examscan_ocr/examscan_ocr.exe`, macOS
`dist/ExamScan OCR.app/Contents/MacOS/examscan_ocr`, or mounted `.dmg` binaries.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_API_KEY = os.environ.get("ADMIN_API_KEY", "ep_admin_master_secret_key_deploy2")


def find_free_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


def http_req(
    url: str,
    method: str = "GET",
    headers: Optional[dict[str, str]] = None,
    body: Optional[bytes] = None,
    timeout: float = 10.0,
) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()), exc.read()


def multipart_form(
    fields: list[tuple[str, str]],
    files: list[tuple[str, str, bytes, str]],
) -> tuple[str, bytes]:
    boundary = f"----ExamScanBoundary{os.urandom(8).hex()}"
    parts: list[bytes] = []
    for name, val in fields:
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{val}\r\n"
            ).encode("utf-8")
        )
    for field_name, filename, data, ctype in files:
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
                f"Content-Type: {ctype}\r\n\r\n"
            ).encode("utf-8")
            + data
            + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return f"multipart/form-data; boundary={boundary}", b"".join(parts)


def make_synthetic_cover_sheet_png() -> bytes:
    """Generates a deterministic synthetic cover sheet PNG without touching data/."""
    img = Image.new("RGB", (850, 1100), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, 810, 140], outline=(160, 40, 40), width=4)
    draw.text((80, 75), "SHRI G. S. INSTITUTE OF TECHNOLOGY & SCIENCE", fill=(160, 40, 40))
    draw.rectangle([500, 190, 790, 260], outline=(180, 40, 40), width=3)
    draw.text((520, 215), "0801CA251001", fill=(20, 20, 20))
    draw.rectangle([60, 520, 790, 860], outline=(180, 40, 40), width=3)
    for y in (580, 650, 720, 790):
        draw.line([(60, y), (790, y)], fill=(180, 40, 40), width=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def make_multi_page_pdf_bytes(num_pages: int = 2) -> bytes:
    pages = []
    for i in range(num_pages):
        img = Image.new("RGB", (240, 320), (245, 245, 252 - i * 8))
        draw = ImageDraw.Draw(img)
        draw.rectangle([20, 20, 220, 300], outline=(80, 80, 180), width=3)
        draw.text((35, 45), f"Page {i + 1}", fill=(20, 20, 40))
        pages.append(img)
    buf = io.BytesIO()
    pages[0].save(buf, format="PDF", save_all=True, append_images=pages[1:])
    return buf.getvalue()


def run_smoke_suite(
    binary_path: Path,
    expected_version: str,
    cwd: Optional[Path] = None,
    port: Optional[int] = None,
    timeout_sec: float = 60.0,
) -> None:
    if not binary_path.is_file():
        raise FileNotFoundError(f"Packaged binary not found: {binary_path}")

    chosen_port = port or find_free_port()
    sandbox = Path(tempfile.mkdtemp(prefix="examscan_pkg_smoke_"))
    state_dir = sandbox / "state"
    temp_dir = sandbox / "tmp"
    state_dir.mkdir(parents=True, exist_ok=True)
    temp_dir.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env["PORT"] = str(chosen_port)
    env["HOST"] = "127.0.0.1"
    env["EXAMSCAN_STATE_DIR"] = str(state_dir)
    env["LOCALAPPDATA"] = str(state_dir)
    env["XDG_DATA_HOME"] = str(state_dir)
    env["TEMP"] = str(temp_dir)
    env["TMP"] = str(temp_dir)
    env["TMPDIR"] = str(temp_dir)
    env["EXAMSCAN_NO_TRAY"] = "1"
    env["EXAMSCAN_NO_GUI"] = "1"
    env["EXAMSCAN_NO_BROWSER"] = "1"
    env["EXAMSCAN_DISABLE_UPDATE_CHECK"] = "1"

    work_dir = cwd if (cwd and cwd.is_dir()) else sandbox
    log_path = sandbox / "packaged_smoke.log"
    log_fp = open(log_path, "w", encoding="utf-8")

    proc = subprocess.Popen(
        [
            str(binary_path),
            "--server",
            "--host",
            "127.0.0.1",
            "--port",
            str(chosen_port),
            "--no-tray",
            "--no-browser",
        ],
        cwd=str(work_dir),
        env=env,
        stdout=log_fp,
        stderr=subprocess.STDOUT,
    )

    base = f"http://127.0.0.1:{chosen_port}"
    auth_headers = {"X-API-Key": DEFAULT_API_KEY}

    try:
        # Layer 2.1: Cold startup & integrity
        deadline = time.monotonic() + timeout_sec
        ready_ok = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                log_fp.flush()
                out = log_path.read_text(encoding="utf-8", errors="replace")
                raise RuntimeError(f"Packaged binary exited early (rc={proc.returncode}):\n{out}")
            try:
                st, _, body = http_req(f"{base}/ready", timeout=2.0)
                if st == 200:
                    rdata = json.loads(body.decode("utf-8"))
                    if rdata.get("ready") is True and rdata.get("checksums_verified") is True:
                        ready_ok = True
                        break
            except Exception:
                pass
            time.sleep(0.5)

        assert ready_ok, f"/ready did not become ready within {timeout_sec}s"
        st_h, _, body_h = http_req(f"{base}/health")
        assert st_h == 200
        hdata = json.loads(body_h.decode("utf-8"))
        assert hdata.get("version") == expected_version, hdata
        print(f"PASS /ready + /health (version={expected_version})")

        st_ui, _, body_ui = http_req(f"{base}/ui/")
        assert st_ui == 200 and b"ExamScan" in body_ui
        st_upd, _, body_upd = http_req(f"{base}/v2/system/update-status")
        assert st_upd == 200
        assert json.loads(body_upd.decode("utf-8")).get("current_version") == expected_version
        print("PASS /ui/ + /v2/system/update-status")

        # Layer 2.2: Auth & error enforcement
        st_unauth, _, _ = http_req(f"{base}/v2/history")
        assert st_unauth == 401, f"Expected 401 on unauth /v2/history, got {st_unauth}"
        ct_bad, pay_bad = multipart_form([], [("file", "note.txt", b"not-an-image", "text/plain")])
        st_bad, _, _ = http_req(
            f"{base}/v2/predict",
            method="POST",
            headers={**auth_headers, "Content-Type": ct_bad},
            body=pay_bad,
        )
        assert st_bad in (400, 422), f"Expected 400/422 on .txt upload, got {st_bad}"
        print("PASS auth (401) & unsupported file rejection")

        # Layer 2.3: Streaming PDF -> staged disk session + traversal guard + predict-staged
        pdf_bytes = make_multi_page_pdf_bytes(2)
        ct_pdf, pay_pdf = multipart_form(
            [("scale", "1.0"), ("mode", "staged")],
            [("file", "bundle.pdf", pdf_bytes, "application/pdf")],
        )
        st_pdf, _, body_pdf = http_req(
            f"{base}/v2/convert-pdf",
            method="POST",
            headers={**auth_headers, "Content-Type": ct_pdf},
            body=pay_pdf,
            timeout=20.0,
        )
        assert st_pdf == 200, f"/v2/convert-pdf {st_pdf}: {body_pdf}"
        pdf_data = json.loads(body_pdf.decode("utf-8"))
        assert pdf_data.get("mode") == "staged" and pdf_data.get("total_pages") == 2, pdf_data
        sid = pdf_data["session_id"]
        pg1 = pdf_data["pages"][0]
        st_img, _, _ = http_req(f"{base}{pg1['image_url']}", headers=auth_headers)
        assert st_img == 200
        st_trav, _, _ = http_req(f"{base}/v2/pdf-sessions/{sid}/../secret.jpg", headers=auth_headers)
        assert st_trav in (400, 404), f"Unexpected path traversal status: {st_trav}"
        ct_ps, pay_ps = multipart_form(
            [("session_id", sid), ("filename", pg1["filename"]), ("extract_question_marks", "true")],
            [],
        )
        st_ps, _, body_ps = http_req(
            f"{base}/v2/predict-staged",
            method="POST",
            headers={**auth_headers, "Content-Type": ct_ps},
            body=pay_ps,
            timeout=20.0,
        )
        assert st_ps == 200, f"/v2/predict-staged {st_ps}: {body_ps}"
        assert list(temp_dir.rglob("upload_pdf_*.pdf")) == []
        print(f"PASS staged PDF flow (session_id={sid}) & temp PDF cleanup")

        # Layer 2.4: /v2/predict + /v2/history split counts + jobs.db in state_dir
        png_bytes = make_synthetic_cover_sheet_png()
        ct_pred, pay_pred = multipart_form(
            [("extract_total_marks", "true"), ("extract_question_marks", "true")],
            [("file", "synthetic.png", png_bytes, "image/png")],
        )
        st_pred, _, body_pred = http_req(
            f"{base}/v2/predict",
            method="POST",
            headers={**auth_headers, "Content-Type": ct_pred},
            body=pay_pred,
            timeout=20.0,
        )
        assert st_pred == 200, f"/v2/predict {st_pred}: {body_pred}"

        hist_payload = json.dumps(
            {
                "exam_name": "Smoke Mix 2.7",
                "subject_code": "CT10718",
                "sheets": [
                    {
                        "id": 1,
                        "final_enrolment": "0801CA251001",
                        "final_total_marks": 50,
                        "needs_review": False,
                        "rescan_recommended": False,
                        "is_confirmed": True,
                        "verified_by_user": True,
                    },
                    {
                        "id": 2,
                        "final_enrolment": "0801CA251002",
                        "final_total_marks": 48,
                        "needs_review": False,
                        "rescan_recommended": False,
                        "is_confirmed": False,
                        "verified_by_user": False,
                    },
                    {
                        "id": 3,
                        "final_enrolment": "0801CA251003",
                        "final_total_marks": 20,
                        "needs_review": True,
                        "rescan_recommended": False,
                        "is_confirmed": False,
                        "verified_by_user": False,
                    },
                ],
            }
        ).encode("utf-8")
        st_hsave, _, body_hsave = http_req(
            f"{base}/v2/history",
            method="POST",
            headers={**auth_headers, "Content-Type": "application/json"},
            body=hist_payload,
        )
        assert st_hsave == 200, f"POST /v2/history {st_hsave}: {body_hsave}"

        st_hlist, _, body_hlist = http_req(f"{base}/v2/history", headers=auth_headers)
        assert st_hlist == 200
        batches = json.loads(body_hlist.decode("utf-8")).get("batches", [])
        assert len(batches) == 1
        b0 = batches[0]
        assert b0["verified_count"] == 1
        assert b0["alright_count"] == 1
        assert b0["ok_count"] == 2
        assert b0["review_count"] == 1
        assert (state_dir / "jobs.db").is_file() or list(state_dir.rglob("jobs.db"))
        print("PASS /v2/predict + Verified/Alright/Check history split + jobs.db location")

        # Layer 2.5: Graceful exit
        st_exit, _, _ = http_req(
            f"{base}/v2/system/exit",
            method="POST",
            headers={**auth_headers, "Content-Type": "application/json"},
            body=b"{}",
        )
        assert st_exit == 200, f"/v2/system/exit returned {st_exit}"
        rc = proc.wait(timeout=15)
        assert rc == 0, f"Process exited with non-zero code: {rc}"
        print("PASS graceful /v2/system/exit (rc=0)")
    finally:
        log_fp.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        shutil.rmtree(sandbox, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run cross-platform Layer 2 packaged app smoke suite")
    parser.add_argument("--binary", required=True, help="Path to packaged examscan_ocr executable")
    parser.add_argument("--version", default=None, help="Expected version string (defaults to VERSION)")
    parser.add_argument("--cwd", default=None, help="Working directory for binary launch")
    parser.add_argument("--port", type=int, default=None, help="Explicit loopback port (defaults to ephemeral free port)")
    parser.add_argument("--timeout", type=float, default=60.0, help="Startup readiness timeout seconds")
    args = parser.parse_args()

    ver = (args.version or (ROOT / "VERSION").read_text(encoding="utf-8")).strip().lstrip("v")
    run_smoke_suite(
        binary_path=Path(args.binary).resolve(),
        expected_version=ver,
        cwd=Path(args.cwd).resolve() if args.cwd else None,
        port=args.port,
        timeout_sec=args.timeout,
    )
    print("PACKAGED APP SMOKE & EVAL SUITE PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

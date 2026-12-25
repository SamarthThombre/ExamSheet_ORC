"""
tests_v2/test_autoupdate.py:
Offline unit and integration tests for ExamScan Desktop auto-update,
version synchronization, release metadata generation, and safe upgrade guards.
"""

from __future__ import annotations

import functools
import hashlib
import http.server
import importlib.util
import json
import socketserver
import threading
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from app.auth import ADMIN_DEFAULT_KEY
from app.main import app
from scripts.check_version_sync import check_sync
from scripts.generate_release_metadata import write_release_metadata

ROOT = Path(__file__).resolve().parents[1]

_updater_spec = importlib.util.spec_from_file_location("examscan_updater", ROOT / "packaging" / "updater.py")
assert _updater_spec and _updater_spec.loader
updater = importlib.util.module_from_spec(_updater_spec)
_updater_spec.loader.exec_module(updater)


class _SilentHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


def _serve_directory(directory: Path):
    handler = functools.partial(_SilentHandler, directory=str(directory))

    class ReusableTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    srv = ReusableTCPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def test_version_sync_passes_on_repository():
    ok, errors, _ = check_sync(ROOT)
    assert ok, f"Version sync failed: {errors}"


def test_semver_comparison():
    assert updater.is_newer_version("2.2.1", "2.2.0") is True
    assert updater.is_newer_version("v2.3.0", "2.2.9") is True
    assert updater.is_newer_version("3.0.0", "2.9.9") is True
    assert updater.is_newer_version("2.2.1", "2.2.1-rc.1") is True
    assert updater.is_newer_version("2.2.1-rc.1", "2.2.1") is False
    assert updater.is_newer_version("2.2.0", "2.2.0") is False
    assert updater.is_newer_version("2.1.9", "2.2.0") is False
    assert updater.is_newer_version("invalid", "2.2.0") is False


def test_updater_check_download_verify_and_tamper_rejection(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    serve_dir = tmp_path / "remote"
    serve_dir.mkdir()

    monkeypatch.setenv("EXAMSCAN_STATE_DIR", str(state_dir))
    monkeypatch.delenv("EXAMSCAN_DISABLE_UPDATE_CHECK", raising=False)
    monkeypatch.setattr(updater, "_current_platform", lambda: "win32")
    monkeypatch.setattr(updater, "_is_windows", lambda: True)

    fake_exe = serve_dir / "ExamScanSetup-9.9.9.exe"
    fake_payload = b"MZ-MOCK-INSTALLER-PAYLOAD" * 64
    fake_exe.write_bytes(fake_payload)
    good_sha = hashlib.sha256(fake_payload).hexdigest()

    srv, base_url = _serve_directory(serve_dir)
    try:
        latest_meta = {
            "version": "9.9.9",
            "tag": "v9.9.9",
            "installer_url": f"{base_url}/ExamScanSetup-9.9.9.exe",
            "installer_filename": "ExamScanSetup-9.9.9.exe",
            "sha256": good_sha,
            "size_bytes": len(fake_payload),
            "release_notes": ["Added faster PDF splitting", "Fixed inspector shortcut"],
            "platforms": {
                "windows": {
                    "url": f"{base_url}/ExamScanSetup-9.9.9.exe",
                    "filename": "ExamScanSetup-9.9.9.exe",
                    "sha256": good_sha,
                    "size_bytes": len(fake_payload),
                }
            },
        }
        (serve_dir / "latest.json").write_text(json.dumps(latest_meta), encoding="utf-8")

        # 1. Check finds update cleanly
        res = updater.check_for_updates("2.2.1", url=f"{base_url}/latest.json")
        assert res["update_available"] is True
        assert res["latest_version"] == "9.9.9"
        assert res["download_state"] == "idle"
        assert updater.get_status_path().exists()

        # 2. Download & SHA-256 verification succeeds
        downloaded = updater.download_and_verify_installer(res)
        assert downloaded.is_file()
        assert downloaded.read_bytes() == fake_payload
        assert updater.load_status("2.2.1")["download_state"] == "ready_to_install"

        # 3. Tampered checksum raises & deletes .part without overwriting good file
        tampered_meta = dict(res)
        tampered_meta["installer_filename"] = "TamperedSetup.exe"
        tampered_meta["sha256"] = "0" * 64
        with pytest.raises(ValueError, match="SHA-256 verification failed"):
            updater.download_and_verify_installer(tampered_meta)
        assert not (updater.get_updates_dir() / "TamperedSetup.exe").exists()
        assert not (updater.get_updates_dir() / "TamperedSetup.exe.part").exists()
    finally:
        srv.shutdown()


def test_updater_offline_and_airgap_disable_fail_silently(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    monkeypatch.setenv("EXAMSCAN_STATE_DIR", str(state_dir))

    # Air-gap env opt-out makes zero network calls
    monkeypatch.setenv("EXAMSCAN_DISABLE_UPDATE_CHECK", "1")
    res_disabled = updater.check_for_updates("2.2.1", url="http://127.0.0.1:1/nonexistent.json")
    assert res_disabled["update_available"] is False
    assert res_disabled["download_state"] == "disabled"

    # Forced check on dead port fails cleanly without raising
    res_offline = updater.check_for_updates("2.2.1", url="http://127.0.0.1:1/latest.json", timeout=0.3, force=True)
    assert res_offline["update_available"] is False
    assert res_offline["download_state"] == "offline"
    assert res_offline["error"]


def test_api_update_status_and_actions_zero_network(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    monkeypatch.setenv("EXAMSCAN_STATE_DIR", str(state_dir))
    monkeypatch.delenv("EXAMSCAN_DISABLE_UPDATE_CHECK", raising=False)

    # Seed update_status.json written by desktop updater
    updater.save_status(
        {
            "checked_at": "2026-11-30T10:00:00Z",
            "current_version": "2.2.0",
            "latest_version": "2.9.0",
            "tag": "v2.9.0",
            "update_available": True,
            "installer_url": "https://github.com/SamarthThombre/ExamSheet_ORC/releases/download/v2.9.0/ExamScanSetup-2.9.0.exe",
            "installer_filename": "ExamScanSetup-2.9.0.exe",
            "sha256": "a" * 64,
            "size_bytes": 1234,
            "release_notes": ["New desktop updater"],
            "download_state": "idle",
            "downloaded_installer": None,
            "error": None,
        }
    )

    with TestClient(app, headers={"X-API-Key": ADMIN_DEFAULT_KEY}) as client:
        r_status = client.get("/v2/system/update-status")
        assert r_status.status_code == 200
        body = r_status.json()
        assert body["update_available"] is True
        assert body["can_install_now"] is True
        assert body["latest_version"] == "2.9.0"

        # Dismiss hides banner only
        r_dismiss = client.post("/v2/system/update-action", json={"action": "dismiss"})
        assert r_dismiss.status_code == 200
        assert r_dismiss.json()["status"]["banner_dismissed"] is True

        # Skip hides update_available
        r_skip = client.post("/v2/system/update-action", json={"action": "skip"})
        assert r_skip.status_code == 200
        assert r_skip.json()["status"]["update_available"] is False

        # Clear skip restores
        r_clear = client.post("/v2/system/update-action", json={"action": "clear_skip"})
        assert r_clear.status_code == 200
        assert r_clear.json()["status"]["update_available"] is True

        # Request install queues local command file cleanly
        r_inst = client.post("/v2/system/update-action", json={"action": "install"})
        assert r_inst.status_code == 200
        assert updater.get_command_path().exists()
        cmd_data = json.loads(updater.get_command_path().read_text(encoding="utf-8"))
        assert cmd_data["action"] == "install"


def test_api_install_refuses_while_active_jobs_exist(tmp_path, monkeypatch):
    from app.jobs import job_store

    state_dir = tmp_path / "state"
    monkeypatch.setenv("EXAMSCAN_STATE_DIR", str(state_dir))
    monkeypatch.setattr(job_store, "list_active_count", lambda: 2)

    with TestClient(app, headers={"X-API-Key": ADMIN_DEFAULT_KEY}) as client:
        r_status = client.get("/v2/system/update-status")
        assert r_status.status_code == 200
        assert r_status.json()["can_install_now"] is False
        assert r_status.json()["active_jobs"] == 2

        r_inst = client.post("/v2/system/update-action", json={"action": "install"})
        assert r_inst.status_code == 409
        assert "OCR job(s)" in r_inst.json()["detail"]


def test_generate_release_metadata_extracts_changelog(tmp_path):
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(
        "# Changelog\n\n## [2.2.1] - 2026-11-30\n- Added Windows CI release workflow\n- Added desktop updater\n\n## [2.2.0] - 2026-11-29\n- Old bullet\n",
        encoding="utf-8",
    )
    inst = tmp_path / "ExamScanSetup-2.2.1.exe"
    inst.write_bytes(b"INSTALLER-BYTES")

    latest_path, sums_path = write_release_metadata(
        version="2.2.1",
        installer_path=inst,
        out_dir=tmp_path,
        repo="SamarthThombre/ExamSheet_ORC",
        changelog_path=changelog,
    )
    meta = json.loads(latest_path.read_text(encoding="utf-8"))
    assert meta["version"] == "2.2.1"
    assert meta["tag"] == "v2.2.1"
    assert meta["release_notes"] == ["Added Windows CI release workflow", "Added desktop updater"]
    assert meta["platforms"]["windows"]["sha256"] == meta["sha256"]
    assert f"{meta['sha256']}  ExamScanSetup-2.2.1.exe" in sums_path.read_text(encoding="utf-8")


def test_trigger_safe_self_upgrade_dry_run_drains_and_builds_helper(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    monkeypatch.setenv("EXAMSCAN_STATE_DIR", str(state_dir))
    monkeypatch.setattr(updater, "_current_platform", lambda: "win32")
    monkeypatch.setattr(updater, "_is_windows", lambda: True)
    installer = tmp_path / "ExamScanSetup-2.2.2.exe"
    installer.write_bytes(b"INSTALLER-EXE-BYTES")
    good_sha = hashlib.sha256(installer.read_bytes()).hexdigest()

    calls = []

    def fake_query(url, headers=None, method="GET", timeout=3.0):
        calls.append((method, url))
        if url.endswith("/v2/system/update-status"):
            return {"current_version": "2.2.1", "active_jobs": 0}
        return {"status": "draining"}

    monkeypatch.setattr(updater, "_query_local_json", fake_query)
    stopped = []
    res = updater.trigger_safe_self_upgrade(
        installer_path=installer,
        api_base_url="http://127.0.0.1:8000",
        api_key=ADMIN_DEFAULT_KEY,
        expected_sha256=good_sha,
        pid=43210,
        relaunch_exe=tmp_path / "examscan_ocr.exe",
        request_stop_fn=lambda: stopped.append(True),
        dry_run=True,
    )
    assert stopped == [True]
    assert ("POST", "http://127.0.0.1:8000/v2/jobs/drain-shutdown") in calls
    helper = Path(res["helper_script"])
    assert helper.is_file()
    text = helper.read_text(encoding="utf-8")
    assert "Wait" in text or "43210" in text
    assert "/SILENT" in text
    helper.unlink(missing_ok=True)


def test_api_system_exit_respects_active_jobs_and_invokes_callback(tmp_path, monkeypatch):
    from app.jobs import job_store

    state_dir = tmp_path / "state"
    monkeypatch.setenv("EXAMSCAN_STATE_DIR", str(state_dir))
    callback_calls = []
    monkeypatch.setattr(app.state, "request_shutdown_fn", lambda: callback_calls.append("shutdown"), raising=False)
    monkeypatch.setattr(job_store, "list_active_count", lambda: 1)
    monkeypatch.setattr(job_store, "initiate_shutdown", lambda: callback_calls.append("drain"))

    with TestClient(app, headers={"X-API-Key": ADMIN_DEFAULT_KEY}) as client:
        # 1. Active job refuses normal exit with 409
        r_conflict = client.post("/v2/system/exit", json={"force": False})
        assert r_conflict.status_code == 409
        assert "OCR job(s)" in r_conflict.json()["detail"]
        assert callback_calls == []

        # 2. force=True succeeds and invokes registered shutdown callback + backup exit command
        r_force = client.post("/v2/system/exit", json={"force": True})
        assert r_force.status_code == 200
        assert r_force.json()["exiting"] is True
        assert r_force.json()["forced"] is True
        assert callback_calls == ["drain", "shutdown"]
        cmd_data = json.loads(updater.get_command_path().read_text(encoding="utf-8"))
        assert cmd_data["action"] == "exit"

        # 3. Idle server succeeds without force
        monkeypatch.setattr(job_store, "list_active_count", lambda: 0)
        r_clean = client.post("/v2/system/exit")
        assert r_clean.status_code == 200
        assert r_clean.json()["exiting"] is True


def test_upgrade_helper_flags_never_use_detached_process(tmp_path, monkeypatch):
    import os
    import subprocess
    import sys

    state_dir = tmp_path / "state"
    monkeypatch.setenv("EXAMSCAN_STATE_DIR", str(state_dir))
    installer = tmp_path / "ExamScanSetup-2.5.1.exe"
    installer.write_bytes(b"INSTALLER-EXE-BYTES")
    good_sha = hashlib.sha256(installer.read_bytes()).hexdigest()

    flags = updater.get_windows_upgrade_creationflags()
    detached_bit = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    create_new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    assert (flags & detached_bit) == 0, "DETACHED_PROCESS causes powershell.exe -File to exit prematurely!"
    assert (flags & create_no_window) == create_no_window
    assert (flags & create_new_group) == create_new_group

    # Verify build_upgrade_helper_script writes Inno /LOG=, -WorkingDirectory, and result log
    script_txt = updater.build_upgrade_helper_script(
        installer_path=installer,
        wait_pid=99999,
        relaunch_exe=tmp_path / "app" / "examscan_ocr.exe",
        log_path=tmp_path / "install.log",
    )
    assert "/LOG=" in script_txt
    assert "last_upgrade_result.txt" in script_txt
    assert "-WorkingDirectory" in script_txt
    assert "Get-Process -Name 'examscan_ocr'" in script_txt

    # Mock Popen when on Windows to confirm DEVNULL stdio & creationflags passed
    popen_calls = []

    def fake_popen(cmd, **kwargs):
        popen_calls.append((cmd, kwargs))
        return object()

    monkeypatch.setattr(updater, "_query_local_json", lambda *a, **k: {"current_version": "2.5.0", "active_jobs": 0})
    monkeypatch.setattr(updater, "_is_windows", lambda: True)
    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    res = updater.trigger_safe_self_upgrade(
        installer_path=installer,
        api_base_url="http://127.0.0.1:8000",
        api_key=ADMIN_DEFAULT_KEY,
        expected_sha256=good_sha,
        relaunch_exe=tmp_path / "examscan_ocr.exe",
        dry_run=False,
    )
    assert len(popen_calls) == 1
    cmd, kw = popen_calls[0]
    assert "powershell.exe" in cmd[0].lower()
    assert kw["stdin"] is subprocess.DEVNULL
    assert kw["stdout"] is subprocess.DEVNULL
    assert kw["stderr"] is subprocess.DEVNULL
    assert kw["creationflags"] == flags
    assert kw["close_fds"] is True
    Path(res["helper_script"]).unlink(missing_ok=True)


def test_windows_windowless_parent_powershell_spawn_survives_exit(tmp_path):
    import os
    import shutil
    import subprocess
    import sys
    import time

    if sys.platform != "win32":
        pytest.skip("Windows-only pythonw.exe windowless spawn integration test")

    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.is_file():
        found = shutil.which("pythonw.exe")
        pythonw = Path(found) if found else None
    if not pythonw or not pythonw.is_file():
        pytest.skip("pythonw.exe unavailable in test Python environment")

    marker = tmp_path / "spawn_survived.txt"
    marker_tmp = tmp_path / "spawn_survived.txt.tmp"
    ps_script = tmp_path / "child_check.ps1"
    ps_script.write_text(
        (
            "Start-Sleep -Milliseconds 300\n"
            f"Set-Content -LiteralPath '{marker_tmp}' -Value 'PS_SURVIVED_OK' -Encoding UTF8\n"
            f"Move-Item -Force -LiteralPath '{marker_tmp}' -Destination '{marker}'\n"
        ),
        encoding="utf-8",
    )

    flags = updater.get_windows_upgrade_creationflags()
    parent_py = tmp_path / "windowless_parent.py"
    parent_py.write_text(
        f"""
import os, subprocess
subprocess.Popen(
    ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-File', r'{ps_script}'],
    stdin=subprocess.DEVNULL,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
    creationflags={flags},
    close_fds=True,
)
os._exit(0)
""",
        encoding="utf-8",
    )

    proc = subprocess.Popen([str(pythonw), str(parent_py)])
    rc = proc.wait(timeout=10)
    assert rc == 0

    content = ""
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if marker.is_file():
            try:
                text = marker.read_text(encoding="utf-8")
                if "PS_SURVIVED_OK" in text:
                    content = text
                    break
            except OSError:
                pass
        time.sleep(0.15)

    assert marker.is_file(), "PowerShell child exited prematurely under pythonw parent!"
    assert "PS_SURVIVED_OK" in content


def test_updater_rejects_truncated_download_by_size_bytes(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    serve_dir = tmp_path / "remote"
    serve_dir.mkdir()
    monkeypatch.setenv("EXAMSCAN_STATE_DIR", str(state_dir))
    monkeypatch.delenv("EXAMSCAN_DISABLE_UPDATE_CHECK", raising=False)

    short_payload = b"MZ-SHORT"
    exe = serve_dir / "ExamScanSetup-9.9.9.exe"
    exe.write_bytes(short_payload)

    srv, base_url = _serve_directory(serve_dir)
    try:
        meta = {
            "current_version": "2.6.0",
            "latest_version": "9.9.9",
            "installer_url": f"{base_url}/ExamScanSetup-9.9.9.exe",
            "installer_filename": "ExamScanSetup-9.9.9.exe",
            "sha256": hashlib.sha256(short_payload).hexdigest(),
            "size_bytes": 1024,
        }
        with pytest.raises(ValueError, match="Download size mismatch"):
            updater.download_and_verify_installer(meta)
        assert not (updater.get_updates_dir() / "ExamScanSetup-9.9.9.exe").exists()
        assert not (updater.get_updates_dir() / "ExamScanSetup-9.9.9.exe.part").exists()
    finally:
        srv.shutdown()


def test_updater_sends_nocache_headers(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    serve_dir = tmp_path / "remote"
    serve_dir.mkdir()
    monkeypatch.setenv("EXAMSCAN_STATE_DIR", str(state_dir))
    monkeypatch.delenv("EXAMSCAN_DISABLE_UPDATE_CHECK", raising=False)
    monkeypatch.setattr(updater, "_current_platform", lambda: "win32")
    monkeypatch.setattr(updater, "_is_windows", lambda: True)

    payload = b"MZ-CACHE-CHECK-BODY"
    (serve_dir / "ExamScanSetup-9.9.9.exe").write_bytes(payload)
    good_sha = hashlib.sha256(payload).hexdigest()
    (serve_dir / "latest.json").write_text(
        json.dumps(
            {
                "version": "9.9.9",
                "tag": "v9.9.9",
                "installer_url": "__URL__",
                "installer_filename": "ExamScanSetup-9.9.9.exe",
                "sha256": good_sha,
                "size_bytes": len(payload),
            }
        ),
        encoding="utf-8",
    )

    seen_headers = []

    class CapturingHandler(_SilentHandler):
        def do_GET(self):
            seen_headers.append({k.lower(): v for k, v in self.headers.items()})
            super().do_GET()

    handler = functools.partial(CapturingHandler, directory=str(serve_dir))
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base_url = f"http://127.0.0.1:{srv.server_address[1]}"
        latest_json = json.loads((serve_dir / "latest.json").read_text(encoding="utf-8"))
        latest_json["installer_url"] = f"{base_url}/ExamScanSetup-9.9.9.exe"
        (serve_dir / "latest.json").write_text(json.dumps(latest_json), encoding="utf-8")

        res = updater.check_for_updates("2.6.0", url=f"{base_url}/latest.json", force=True)
        downloaded = updater.download_and_verify_installer(res)
        assert downloaded.is_file()
        assert len(seen_headers) == 2
        for hdr in seen_headers:
            assert hdr.get("cache-control") == "no-cache"
    finally:
        srv.shutdown()
        srv.server_close()


def test_release_workflow_single_tag_trigger_and_atomic_publish():
    ci_wf = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    win_wf = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    mac_wf = (ROOT / ".github" / "workflows" / "release-macos.yml").read_text(encoding="utf-8")

    for wf_name, wf in (("release.yml", win_wf), ("release-macos.yml", mac_wf)):
        assert "tags:" in wf and '"v*"' in wf, f"{wf_name} must trigger on v* tags"
        assert "branches:" not in wf, f"{wf_name} must not trigger duplicate builds on main pushes"

    assert "macos-15" in ci_wf and "macos-15-intel" in ci_wf and "fail-fast: false" in ci_wf
    assert "draft: true" in win_wf and "draft: false" in win_wf
    assert "ExamScanSetup-" in win_wf and "latest.json" in win_wf and "SHA256SUMS.txt" in win_wf
    assert "latest-macos.json" not in win_wf and ".dmg" not in win_wf

    mac_build_sh = (ROOT / "packaging" / "macos" / "build_mac_dmg.sh").read_text(encoding="utf-8")
    assert "macos-15" in mac_wf and "macos-15-intel" in mac_wf and "fail-fast: false" in mac_wf
    assert "arm64" in mac_wf and "x86_64" in mac_wf
    assert "RUN_APP_SMOKE" in mac_wf and "RUN_DMG_SMOKE" in mac_wf
    assert "smoke_test_packaged_app.py" in mac_build_sh and "smoke_test_packaged_app.py" in win_wf
    assert "latest-macos.json" in mac_wf and "SHA256SUMS-macos.txt" in mac_wf
    assert "already_published" in win_wf
    assert "--draft=false" in mac_wf
    # macOS workflow must never overwrite Windows manifests or setup installers
    assert "ExamScanSetup-" not in mac_wf
    assert "latest.json" not in mac_wf.replace("latest-macos.json", "")

    from packaging.markers import Marker

    req_lines = [
        ln.strip()
        for ln in (ROOT / "requirements-prod.txt").read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#") and ln.strip().lower().startswith("onnxruntime")
    ]
    for env in (
        {"sys_platform": "win32", "platform_machine": "AMD64"},
        {"sys_platform": "linux", "platform_machine": "x86_64"},
        {"sys_platform": "darwin", "platform_machine": "arm64"},
        {"sys_platform": "darwin", "platform_machine": "x86_64"},
    ):
        matched = [
            ln.split(";", 1)[0].strip()
            for ln in req_lines
            if ";" not in ln or Marker(ln.split(";", 1)[1].strip()).evaluate(env)
        ]
        assert len(matched) == 1, f"Expected exactly 1 onnxruntime requirement for {env}, got {matched}"
    x64_req = [
        ln.split(";", 1)[0].strip()
        for ln in req_lines
        if ";" not in ln or Marker(ln.split(";", 1)[1].strip()).evaluate({"sys_platform": "darwin", "platform_machine": "x86_64"})
    ][0]
    assert x64_req == "onnxruntime==1.23.2"


def test_macos_updater_isolation_and_dmg_upgrade(tmp_path, monkeypatch):
    import platform
    import subprocess

    state_dir = tmp_path / "state"
    serve_dir = tmp_path / "remote"
    serve_dir.mkdir()
    monkeypatch.setenv("EXAMSCAN_STATE_DIR", str(state_dir))
    monkeypatch.delenv("EXAMSCAN_DISABLE_UPDATE_CHECK", raising=False)

    dmg_arm = serve_dir / "ExamScan-9.9.9-mac-arm64.dmg"
    dmg_arm_bytes = b"UDIF-DMG-ARM64-PAYLOAD" * 128
    dmg_arm.write_bytes(dmg_arm_bytes)

    dmg_x64 = serve_dir / "ExamScan-9.9.9-mac-x86_64.dmg"
    dmg_x64_bytes = b"UDIF-DMG-X86_64-PAYLOAD" * 96
    dmg_x64.write_bytes(dmg_x64_bytes)

    latest_mac, sums_mac = write_release_metadata(
        version="9.9.9",
        out_dir=serve_dir,
        out_prefix="macos",
        assets=[("darwin-arm64", dmg_arm), ("darwin-x86_64", dmg_x64)],
    )
    assert latest_mac.name == "latest-macos.json"
    assert sums_mac.name == "SHA256SUMS-macos.txt"
    sums_text = sums_mac.read_text(encoding="utf-8")
    assert dmg_arm.name in sums_text and dmg_x64.name in sums_text

    assert updater.get_latest_metadata_url("darwin") == updater.LATEST_JSON_MAC_URL
    assert updater.get_latest_metadata_url("win32") == updater.LATEST_JSON_URL

    # Ensure Windows-only metadata NEVER feeds darwin updates
    monkeypatch.setattr(updater, "_current_platform", lambda: "darwin")
    monkeypatch.setattr(updater, "_is_windows", lambda: False)
    win_only_meta = {
        "version": "9.9.9",
        "installer_url": "https://github.com/SamarthThombre/ExamSheet_ORC/releases/download/v9.9.9/ExamScanSetup-9.9.9.exe",
        "installer_filename": "ExamScanSetup-9.9.9.exe",
        "platforms": {"windows": {"url": "https://example.com/ExamScanSetup-9.9.9.exe"}},
    }
    url_mac, fn_mac, _, _ = updater._resolve_platform_asset(win_only_meta, "9.9.9", platform_name="darwin", machine="arm64")
    assert url_mac == "" and fn_mac == ""

    # Serve combined latest-macos.json via loopback HTTP and verify both arm64 and x86_64 routing
    srv, base_url = _serve_directory(serve_dir)
    try:
        meta_json = json.loads(latest_mac.read_text(encoding="utf-8"))
        meta_json["installer_url"] = f"{base_url}/{dmg_arm.name}"
        meta_json["platforms"]["darwin-arm64"]["url"] = f"{base_url}/{dmg_arm.name}"
        meta_json["platforms"]["darwin-x86_64"]["url"] = f"{base_url}/{dmg_x64.name}"
        latest_mac.write_text(json.dumps(meta_json), encoding="utf-8")

        # 1. Apple Silicon (arm64) routing
        monkeypatch.setattr(platform, "machine", lambda: "arm64")
        res_arm = updater.check_for_updates("2.6.1", url=f"{base_url}/latest-macos.json", force=True)
        assert res_arm["update_available"] is True
        assert res_arm["installer_filename"] == dmg_arm.name
        assert int(res_arm["size_bytes"]) == len(dmg_arm_bytes)

        # 2. Intel (x86_64) routing + download + open Finder upgrade
        monkeypatch.setattr(platform, "machine", lambda: "x86_64")
        res_x64 = updater.check_for_updates("2.6.1", url=f"{base_url}/latest-macos.json", force=True)
        assert res_x64["update_available"] is True
        assert res_x64["installer_filename"] == dmg_x64.name
        assert int(res_x64["size_bytes"]) == len(dmg_x64_bytes)

        downloaded = updater.download_and_verify_installer(res_x64)
        assert downloaded.is_file() and downloaded.name == dmg_x64.name

        popen_calls = []
        monkeypatch.setattr(updater, "_query_local_json", lambda *a, **k: {"current_version": "2.6.1", "active_jobs": 0})
        monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: popen_calls.append(cmd))

        up_res = updater.trigger_safe_self_upgrade(
            installer_path=downloaded,
            api_base_url="http://127.0.0.1:8000",
            api_key=ADMIN_DEFAULT_KEY,
            expected_sha256=res_x64["sha256"],
            expected_size_bytes=res_x64["size_bytes"],
            dry_run=False,
        )
        assert up_res["platform"] == "darwin"
        assert up_res["helper_script"] is None
        assert len(popen_calls) == 1
        assert popen_calls[0][0] == "open"
        assert Path(popen_calls[0][1]) == downloaded
    finally:
        srv.shutdown()
        srv.server_close()


def test_routers_v2_get_update_state_dir_posix_and_darwin(tmp_path, monkeypatch):
    from app.routers_v2 import _get_update_state_dir

    monkeypatch.delenv("EXAMSCAN_STATE_DIR", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))

    monkeypatch.setattr("sys.platform", "darwin")
    p_mac = _get_update_state_dir(os_name="posix")
    assert p_mac == tmp_path / "Library" / "Application Support" / "ExamScan"
    assert p_mac.is_dir()

    monkeypatch.setattr("sys.platform", "linux")
    p_linux = _get_update_state_dir(os_name="posix")
    assert p_linux == tmp_path / ".local" / "share" / "ExamScan"
    assert p_linux.is_dir()


def test_updater_isolated_platform_mock_preserves_stdlib_urllib_and_ssl(tmp_path, monkeypatch):
    import ast
    import urllib.request

    # Guard against mutating global sys.platform to 'win32' in autoupdate tests
    # (which crashes stdlib ssl.load_default_certs during lazy build_opener() on Linux/macOS).
    src = (ROOT / "tests_v2" / "test_autoupdate.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and len(node.args) >= 2:
            a0, a1 = node.args[0], node.args[1]
            if (
                isinstance(a0, ast.Constant)
                and isinstance(a1, ast.Constant)
                and a0.value == "sys.platform"
                and a1.value == "win32"
            ):
                pytest.fail(f"Unsafe global sys.platform='win32' monkeypatch at line {node.lineno}; mock updater._current_platform instead")

    state_dir = tmp_path / "state"
    serve_dir = tmp_path / "remote"
    serve_dir.mkdir()
    monkeypatch.setenv("EXAMSCAN_STATE_DIR", str(state_dir))
    monkeypatch.delenv("EXAMSCAN_DISABLE_UPDATE_CHECK", raising=False)
    monkeypatch.setattr(updater, "_current_platform", lambda: "win32")
    monkeypatch.setattr(updater, "_is_windows", lambda: True)
    monkeypatch.setattr(urllib.request, "_opener", None)

    payload = b"MZ-OPENER-LAZY-INIT"
    (serve_dir / "ExamScanSetup-9.9.9.exe").write_bytes(payload)
    sha = hashlib.sha256(payload).hexdigest()
    srv, base_url = _serve_directory(serve_dir)
    try:
        (serve_dir / "latest.json").write_text(
            json.dumps(
                {
                    "version": "9.9.9",
                    "tag": "v9.9.9",
                    "platforms": {
                        "windows": {
                            "url": f"{base_url}/ExamScanSetup-9.9.9.exe",
                            "filename": "ExamScanSetup-9.9.9.exe",
                            "sha256": sha,
                            "size_bytes": len(payload),
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        res = updater.check_for_updates("2.8.2", url=f"{base_url}/latest.json")
        assert res["update_available"] is True
        assert res["error"] is None
        assert res["installer_filename"] == "ExamScanSetup-9.9.9.exe"
    finally:
        srv.shutdown()
        srv.server_close()






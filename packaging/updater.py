"""
packaging/updater.py:
Air-gap-respecting update checker and safe self-upgrade orchestrator for
ExamScan Desktop. Lives exclusively under packaging/ (never imported by app/
or ocr_v2/) so server routes remain 100% zero-outbound-network.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

LATEST_JSON_URL = "https://github.com/SamarthThombre/ExamSheet_ORC/releases/latest/download/latest.json"
LATEST_JSON_MAC_URL = "https://github.com/SamarthThombre/ExamSheet_ORC/releases/latest/download/latest-macos.json"
_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+.*)?$")


def _current_platform() -> str:
    return sys.platform


def get_latest_metadata_url(platform_name: Optional[str] = None) -> str:
    plat = _current_platform() if platform_name is None else platform_name
    if plat == "darwin":
        return LATEST_JSON_MAC_URL
    return LATEST_JSON_URL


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
    elif (_current_platform() if platform_name is None else platform_name) == "darwin":
        p = Path.home() / "Library" / "Application Support" / "ExamScan"
    else:
        xdg_data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        p = Path(xdg_data) / "ExamScan"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_status_path() -> Path:
    return get_state_dir() / "update_status.json"


def get_prefs_path() -> Path:
    return get_state_dir() / "update_prefs.json"


def get_command_path() -> Path:
    return get_state_dir() / "update_command.json"


def get_updates_dir() -> Path:
    d = get_state_dir() / "updates"
    d.mkdir(parents=True, exist_ok=True)
    return d


def parse_semver(version_str: str) -> tuple[int, int, int, int, tuple]:
    """
    Parse semantic version into a comparable tuple.
    Stable releases rank higher than prereleases of the same X.Y.Z.
    """
    m = _SEMVER_RE.match((version_str or "").strip())
    if not m:
        raise ValueError(f"Invalid semantic version: {version_str!r}")
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
    pre_raw = m.group(4)
    if not pre_raw:
        return (major, minor, patch, 1, ())
    pre_parts = tuple(int(tok) if tok.isdigit() else tok for tok in pre_raw.split("."))
    return (major, minor, patch, 0, pre_parts)


def is_newer_version(candidate: str, current: str) -> bool:
    try:
        cand_t = parse_semver(candidate)
        curr_t = parse_semver(current)
    except ValueError:
        return False
    # Compare core + release stability flag first, then pre-release parts cleanly
    if cand_t[:4] != curr_t[:4]:
        return cand_t[:4] > curr_t[:4]
    if cand_t[4] == curr_t[4]:
        return False
    for a, b in zip(cand_t[4], curr_t[4]):
        if type(a) is type(b):
            if a != b:
                return a > b
        else:
            # Numeric identifiers always sort lower than non-numeric per SemVer 2.0
            return isinstance(b, int)
    return len(cand_t[4]) > len(curr_t[4])


def _read_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.exists():
        return dict(default)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else dict(default)
    except Exception:
        return dict(default)


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def load_prefs() -> dict[str, Any]:
    return _read_json(
        get_prefs_path(),
        {"skipped_version": None, "dismissed_version": None, "auto_check": True},
    )


def save_prefs(prefs: dict[str, Any]) -> None:
    _write_json(get_prefs_path(), prefs)


def load_status(current_version: str = "0.0.0") -> dict[str, Any]:
    default = {
        "checked_at": None,
        "current_version": current_version,
        "latest_version": None,
        "tag": None,
        "update_available": False,
        "installer_url": None,
        "installer_filename": None,
        "sha256": None,
        "size_bytes": None,
        "release_notes": [],
        "download_state": "idle",
        "downloaded_installer": None,
        "error": None,
    }
    data = _read_json(get_status_path(), default)
    if current_version and current_version != "0.0.0":
        data["current_version"] = current_version
    return data


def save_status(status: dict[str, Any]) -> None:
    _write_json(get_status_path(), status)


def is_update_check_disabled() -> bool:
    if os.environ.get("EXAMSCAN_DISABLE_UPDATE_CHECK", "").lower() in {"1", "true", "yes"}:
        return True
    prefs = load_prefs()
    return prefs.get("auto_check") is False


def _validate_download_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme == "https" and parsed.netloc:
        return
    if parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost"}:
        return
    raise ValueError(f"Unsupported or insecure update URL: {url!r}")


def _resolve_platform_asset(
    meta: dict[str, Any],
    latest_ver: str,
    platform_name: Optional[str] = None,
    machine: Optional[str] = None,
) -> tuple[str, str, str, Any]:
    plat = _current_platform() if platform_name is None else platform_name
    platforms = meta.get("platforms") if isinstance(meta.get("platforms"), dict) else {}

    if plat == "darwin":
        mach = (machine or platform.machine() or "").lower()
        arch_key = "darwin-x86_64" if ("x86_64" in mach or "amd64" in mach) else "darwin-arm64"
        has_arch_specific = ("darwin-arm64" in platforms) or ("darwin-x86_64" in platforms)
        mac_meta = platforms.get(arch_key) if has_arch_specific else platforms.get("darwin")
        if isinstance(mac_meta, dict) and mac_meta.get("url"):
            installer_url = str(mac_meta.get("url") or "").strip()
            if installer_url.lower().endswith(".exe"):
                return "", "", "", None
            installer_fn = str(
                mac_meta.get("filename") or f"ExamScan-{latest_ver}-mac-{arch_key.split('-', 1)[1]}.dmg"
            ).strip()
            sha256_val = str(mac_meta.get("sha256") or "").strip().lower()
            size_bytes = mac_meta.get("size_bytes")
            return installer_url, installer_fn, sha256_val, size_bytes

        # Top-level fallback only when no darwin-* entries exist and URL is actually a .dmg
        if not has_arch_specific:
            top_url = str(meta.get("installer_url") or "").strip()
            top_fn = str(meta.get("installer_filename") or "").strip()
            if top_url.lower().endswith(".dmg") or top_fn.lower().endswith(".dmg"):
                return (
                    top_url,
                    top_fn or f"ExamScan-{latest_ver}-mac-{arch_key.split('-', 1)[1]}.dmg",
                    str(meta.get("sha256") or "").strip().lower(),
                    meta.get("size_bytes"),
                )
        return "", "", "", None

    win_meta = platforms.get("windows") if isinstance(platforms.get("windows"), dict) else {}
    installer_url = str(win_meta.get("url") or meta.get("installer_url") or "").strip()
    installer_fn = str(
        win_meta.get("filename")
        or meta.get("installer_filename")
        or f"ExamScanSetup-{latest_ver}.exe"
    ).strip()
    sha256_val = str(win_meta.get("sha256") or meta.get("sha256") or "").strip().lower()
    size_bytes = win_meta.get("size_bytes") if win_meta.get("size_bytes") is not None else meta.get("size_bytes")
    return installer_url, installer_fn, sha256_val, size_bytes


def check_for_updates(
    current_version: str,
    url: Optional[str] = None,
    timeout: float = 2.5,
    force: bool = False,
) -> dict[str, Any]:
    """
    Checks GitHub Release metadata (`latest.json` on Windows, `latest-macos.json` on macOS)
    once and persists `update_status.json`. Fails silently offline.
    """
    now_iso = datetime.now(timezone.utc).isoformat()
    prefs = load_prefs()

    if not force and is_update_check_disabled():
        status = load_status(current_version)
        status.update(
            {
                "checked_at": now_iso,
                "current_version": current_version,
                "update_available": False,
                "download_state": "disabled",
                "error": None,
            }
        )
        save_status(status)
        return status

    target_url = (url or os.environ.get("EXAMSCAN_UPDATE_URL") or get_latest_metadata_url()).strip()
    status = load_status(current_version)
    try:
        _validate_download_url(target_url)
        req = urllib.request.Request(
            target_url,
            headers={
                "User-Agent": f"ExamScanDesktop/{current_version}",
                "Cache-Control": "no-cache",
                "Pragma": "no-cache",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                raise RuntimeError(f"HTTP {resp.status}")
            raw_text = resp.read().decode("utf-8")
        meta = json.loads(raw_text)
        if not isinstance(meta, dict):
            raise ValueError("Malformed latest.json payload")

        latest_ver = str(meta.get("version") or "").strip().lstrip("v")
        installer_url, installer_fn, sha256_val, size_bytes = _resolve_platform_asset(meta, latest_ver)
        notes = meta.get("release_notes") or []
        if not isinstance(notes, list):
            notes = [str(notes)]

        newer = is_newer_version(latest_ver, current_version) and bool(installer_url)
        skipped = prefs.get("skipped_version") == latest_ver
        downloaded_path = get_updates_dir() / installer_fn if installer_fn else None
        already_downloaded = bool(
            newer
            and downloaded_path is not None
            and downloaded_path.is_file()
            and (size_bytes is None or downloaded_path.stat().st_size == int(size_bytes))
            and sha256_val
            and sha256_file(downloaded_path).lower() == sha256_val
        )

        status.update(
            {
                "checked_at": now_iso,
                "current_version": current_version,
                "latest_version": latest_ver or None,
                "tag": str(meta.get("tag") or f"v{latest_ver}"),
                "update_available": bool(newer and not skipped),
                "installer_url": installer_url or None,
                "installer_filename": installer_fn or None,
                "sha256": sha256_val or None,
                "size_bytes": int(size_bytes) if size_bytes is not None else None,
                "release_notes": [str(n) for n in notes],
                "download_state": (
                    "ready_to_install"
                    if already_downloaded
                    else ("idle" if newer else "up_to_date")
                ),
                "downloaded_installer": str(downloaded_path) if already_downloaded else None,
                "error": None,
            }
        )
        save_status(status)
        return status
    except Exception as exc:
        status.update(
            {
                "checked_at": now_iso,
                "current_version": current_version,
                "download_state": "offline",
                "error": f"{type(exc).__name__}: {exc}",
            }
        )
        save_status(status)
        return status


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def download_and_verify_installer(
    meta: dict[str, Any],
    timeout: float = 120.0,
) -> Path:
    """
    Downloads the installer `.exe` and verifies its SHA-256 digest before returning.
    Deletes corrupt/tampered downloads immediately.
    """
    installer_url = str(meta.get("installer_url") or "").strip()
    expected_sha = str(meta.get("sha256") or "").strip().lower()
    raw_size = meta.get("size_bytes")
    try:
        expected_size = int(raw_size) if raw_size is not None and int(raw_size) > 0 else None
    except (TypeError, ValueError):
        expected_size = None
    filename = Path(str(meta.get("installer_filename") or "ExamScanSetup.exe")).name
    if not installer_url:
        raise ValueError("Missing installer_url in update metadata.")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        raise ValueError("Missing or malformed SHA-256 checksum in update metadata.")

    _validate_download_url(installer_url)
    dest_dir = get_updates_dir()
    final_path = dest_dir / filename
    part_path = dest_dir / f"{filename}.part"

    status = load_status(str(meta.get("current_version") or "0.0.0"))
    status.update({"download_state": "downloading", "error": None})
    save_status(status)

    if (
        final_path.is_file()
        and (expected_size is None or final_path.stat().st_size == expected_size)
        and sha256_file(final_path).lower() == expected_sha
    ):
        status.update({"download_state": "ready_to_install", "downloaded_installer": str(final_path)})
        save_status(status)
        return final_path

    hasher = hashlib.sha256()
    downloaded_bytes = 0
    try:
        req = urllib.request.Request(
            installer_url,
            headers={
                "User-Agent": f"ExamScanDesktop/{status.get('current_version', '0.0.0')}",
                "Cache-Control": "no-cache",
                "Pragma": "no-cache",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                raise RuntimeError(f"HTTP {resp.status} while downloading installer")
            with open(part_path, "wb") as out:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    downloaded_bytes += len(chunk)
                    hasher.update(chunk)
                    out.write(chunk)

        if expected_size is not None and downloaded_bytes != expected_size:
            part_path.unlink(missing_ok=True)
            raise ValueError(
                f"Download size mismatch for {filename}: expected {expected_size} bytes, got {downloaded_bytes} bytes"
            )

        actual_sha = hasher.hexdigest().lower()
        if actual_sha != expected_sha:
            part_path.unlink(missing_ok=True)
            raise ValueError(
                f"SHA-256 verification failed for {filename}: expected {expected_sha}, got {actual_sha}"
            )

        shutil.move(str(part_path), str(final_path))
        status.update(
            {
                "download_state": "ready_to_install",
                "downloaded_installer": str(final_path),
                "error": None,
            }
        )
        save_status(status)
        return final_path
    except Exception as exc:
        part_path.unlink(missing_ok=True)
        status.update({"download_state": "error", "error": str(exc)})
        save_status(status)
        raise


def _query_local_json(url: str, headers: Optional[dict[str, str]] = None, method: str = "GET", timeout: float = 3.0) -> dict[str, Any]:
    req = urllib.request.Request(url, method=method, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _is_windows() -> bool:
    return os.name == "nt"


def get_windows_upgrade_creationflags() -> int:
    """
    Use CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP instead of DETACHED_PROCESS.
    Combining DETACHED_PROCESS causes powershell.exe -File to exit immediately (rc=0) on Windows.
    """
    return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
    )


def build_upgrade_helper_script(
    installer_path: Path,
    wait_pid: int,
    relaunch_exe: Optional[Path] = None,
    log_path: Optional[Path] = None,
) -> str:
    """Builds a hidden PowerShell upgrade script that waits for all processes to unlock, installs silently with logging, and relaunches."""
    inst_escaped = str(installer_path).replace("'", "''")
    resolved_log = log_path or (get_updates_dir() / "last_install.log")
    resolved_result = resolved_log.parent / "last_upgrade_result.txt"
    log_escaped = str(resolved_log).replace("'", "''")
    res_escaped = str(resolved_result).replace("'", "''")

    relaunch_block = ""
    if relaunch_exe is not None:
        exe_escaped = str(relaunch_exe).replace("'", "''")
        exe_dir_escaped = str(relaunch_exe.parent).replace("'", "''")
        relaunch_block = f"""
  if ($proc -and $proc.ExitCode -eq 0 -and (Test-Path '{exe_escaped}')) {{
    Start-Process -FilePath '{exe_escaped}' -WorkingDirectory '{exe_dir_escaped}'
  }}
"""
    return f"""$ErrorActionPreference = 'SilentlyContinue'
$targetPid = {int(wait_pid)}
for ($i = 0; $i -lt 60; $i++) {{
  $p = Get-Process -Id $targetPid -ErrorAction SilentlyContinue
  $workers = Get-Process -Name 'examscan_ocr' -ErrorAction SilentlyContinue
  if (-not $p -and -not $workers) {{ break }}
  Start-Sleep -Milliseconds 500
}}
Start-Sleep -Milliseconds 400
$logArg = '/LOG=' + '{log_escaped}'
$proc = Start-Process -FilePath '{inst_escaped}' -ArgumentList '/SILENT','/NORESTART','/SUPPRESSMSGBOXES',$logArg -Wait -PassThru
$exitCode = if ($proc) {{ $proc.ExitCode }} else {{ -1 }}
Set-Content -LiteralPath '{res_escaped}' -Value ("EXIT=" + $exitCode + " AT=" + [DateTime]::UtcNow.ToString('o')) -Encoding UTF8
{relaunch_block}
Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue
"""


def trigger_mac_dmg_upgrade(
    dmg_path: Path,
    expected_sha256: Optional[str] = None,
    expected_size_bytes: Optional[int] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Verifies downloaded macOS `.dmg` size & SHA-256 and reveals/opens it in Finder."""
    if not dmg_path.is_file():
        raise FileNotFoundError(f"Verified macOS disk image not found: {dmg_path}")
    if expected_size_bytes is not None and dmg_path.stat().st_size != int(expected_size_bytes):
        raise ValueError(
            f"macOS disk image size mismatch: expected {expected_size_bytes}, got {dmg_path.stat().st_size}"
        )
    if expected_sha256:
        actual = sha256_file(dmg_path).lower()
        if actual != expected_sha256.strip().lower():
            raise ValueError("macOS disk image SHA-256 check failed immediately prior to opening.")
    if not dry_run:
        subprocess.Popen(
            ["open", str(dmg_path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    return {
        "launched": not dry_run,
        "platform": "darwin",
        "helper_script": None,
        "installer_path": str(dmg_path),
    }


def trigger_safe_self_upgrade(
    installer_path: Path,
    api_base_url: str,
    api_key: str,
    expected_sha256: Optional[str] = None,
    expected_size_bytes: Optional[int] = None,
    pid: Optional[int] = None,
    relaunch_exe: Optional[Path] = None,
    request_stop_fn: Optional[Callable[[], None]] = None,
    dry_run: bool = False,
    log_path: Optional[Path] = None,
) -> dict[str, Any]:
    """
    Safely drains active jobs, stops the running server so DB/ONNX files unlock,
    and launches the OS-appropriate upgrade flow (Windows PowerShell installer or macOS Finder `.dmg`).
    """
    base = api_base_url.rstrip("/")
    try:
        status_info = _query_local_json(f"{base}/v2/system/update-status", timeout=3.0)
        active_jobs = int(status_info.get("active_jobs", 0))
        if active_jobs > 0:
            raise RuntimeError(f"Cannot install update while {active_jobs} OCR job(s) are active.")
        cur_ver = str(status_info.get("current_version") or "0.0.0")
    except RuntimeError:
        raise
    except Exception:
        # Allow upgrade when supervisor already drained/stopped the local worker cleanly
        cur_ver = str(load_status().get("current_version") or "0.0.0")

    if not installer_path.is_file():
        raise FileNotFoundError(f"Verified installer not found: {installer_path}")

    if expected_size_bytes is not None and installer_path.stat().st_size != int(expected_size_bytes):
        raise ValueError(
            f"Installer size mismatch: expected {expected_size_bytes}, got {installer_path.stat().st_size}"
        )

    if expected_sha256:
        actual = sha256_file(installer_path).lower()
        if actual != expected_sha256.strip().lower():
            raise ValueError("Installer SHA-256 check failed immediately prior to execution.")

    if _current_platform() == "darwin" and not _is_windows():
        mac_res = trigger_mac_dmg_upgrade(
            dmg_path=installer_path,
            expected_sha256=expected_sha256,
            expected_size_bytes=expected_size_bytes,
            dry_run=dry_run,
        )
        status = load_status(cur_ver)
        status.update({"download_state": "ready_to_install", "error": None})
        save_status(status)
        if request_stop_fn is not None:
            request_stop_fn()
        return mac_res

    status = load_status(cur_ver)
    status.update({"download_state": "installing", "error": None})
    save_status(status)

    resolved_log = log_path or (get_updates_dir() / "last_install.log")
    script_text = build_upgrade_helper_script(
        installer_path=installer_path,
        wait_pid=pid if pid is not None else os.getpid(),
        relaunch_exe=relaunch_exe,
        log_path=resolved_log,
    )
    helper_path = Path(tempfile.gettempdir()) / f"examscan_upgrade_{os.getpid()}.ps1"
    helper_path.write_text(script_text, encoding="utf-8")

    # Drain fastAPI job worker before stopping uvicorn
    try:
        _query_local_json(
            f"{base}/v2/jobs/drain-shutdown",
            headers={"X-API-Key": api_key},
            method="POST",
            timeout=5.0,
        )
    except Exception:
        pass

    if not dry_run and _is_windows():
        creationflags = get_windows_upgrade_creationflags()
        subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-File",
                str(helper_path),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            close_fds=True,
        )

    if request_stop_fn is not None:
        request_stop_fn()

    return {
        "launched": not dry_run,
        "helper_script": str(helper_path),
        "installer_path": str(installer_path),
        "install_log": str(resolved_log),
    }


def process_pending_update_command(
    current_version: str,
    api_base_url: str,
    api_key: str,
    relaunch_exe: Optional[Path] = None,
    request_stop_fn: Optional[Callable[[], None]] = None,
    notify_fn: Optional[Callable[[str, str], None]] = None,
    dry_run: bool = False,
) -> Optional[dict[str, Any]]:
    """
    Consumes update_command.json written by FastAPI UI actions and performs
    network check / download / safe upgrade outside app/.
    """
    cmd_path = get_command_path()
    if not cmd_path.exists():
        return None
    cmd = _read_json(cmd_path, {})
    try:
        cmd_path.unlink(missing_ok=True)
    except Exception:
        pass

    action = str(cmd.get("action") or "").strip().lower()
    if action == "exit":
        if request_stop_fn is not None:
            request_stop_fn()
        return {"exiting": True}

    if action == "check":
        res = check_for_updates(current_version=current_version, force=True)
        if notify_fn:
            if res.get("update_available"):
                notify_fn(
                    "ExamScan Update Available",
                    f"Version {res.get('latest_version')} is ready to install.",
                )
            elif res.get("download_state") == "offline":
                notify_fn("Update Check Offline", "Could not reach GitHub Releases while offline.")
            else:
                notify_fn("ExamScan Up to Date", f"You are running the latest version ({current_version}).")
        return res

    if action == "install":
        status = check_for_updates(current_version=current_version, force=True)
        if not status.get("installer_url"):
            status.update({"download_state": "error", "error": "No newer release installer available."})
            save_status(status)
            if notify_fn:
                notify_fn("ExamScan Update", "No newer release installer was found.")
            return status
        try:
            inst_path = download_and_verify_installer(status)
            trigger_safe_self_upgrade(
                installer_path=inst_path,
                api_base_url=cmd.get("api_base_url") or api_base_url,
                api_key=api_key,
                expected_sha256=status.get("sha256"),
                expected_size_bytes=status.get("size_bytes"),
                relaunch_exe=relaunch_exe,
                request_stop_fn=request_stop_fn,
                dry_run=dry_run,
            )
            return load_status(current_version)
        except Exception as exc:
            st = load_status(current_version)
            st.update({"download_state": "error", "error": str(exc)})
            save_status(st)
            if notify_fn:
                notify_fn("ExamScan Update Failed", str(exc))
            return st

    return None

"""
scripts/check_version_sync.py: Verify that VERSION, app/config.py,
packaging/ExamScanInstaller.iss, frontend/index.html, and manifest.json
all declare the exact same semantic version string.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")


def collect_versions(root: Path = ROOT) -> dict[str, str | None]:
    versions: dict[str, str | None] = {}

    ver_file = root / "VERSION"
    versions["VERSION"] = ver_file.read_text(encoding="utf-8").strip() if ver_file.exists() else None

    cfg_file = root / "app" / "config.py"
    if cfg_file.exists():
        m = re.search(r'APP_VERSION\s*:\s*str\s*=\s*"([^"]+)"', cfg_file.read_text(encoding="utf-8"))
        versions["app/config.py:APP_VERSION"] = m.group(1) if m else None
    else:
        versions["app/config.py:APP_VERSION"] = None

    iss_file = root / "packaging" / "ExamScanInstaller.iss"
    if iss_file.exists():
        m = re.search(r'#define\s+AppVersion\s+"([^"]+)"', iss_file.read_text(encoding="utf-8"))
        versions["packaging/ExamScanInstaller.iss:AppVersion"] = m.group(1) if m else None
    else:
        versions["packaging/ExamScanInstaller.iss:AppVersion"] = None

    html_file = root / "frontend" / "index.html"
    if html_file.exists():
        html = html_file.read_text(encoding="utf-8")
        m_css = re.search(r'styles\.css\?v=([^"\']+)', html)
        m_js = re.search(r'app\.js\?v=([^"\']+)', html)
        m_badge = re.search(r'brand-version-badge[^>]*>v([^<]+)<', html)
        versions["frontend/index.html:styles.css"] = m_css.group(1) if m_css else None
        versions["frontend/index.html:app.js"] = m_js.group(1) if m_js else None
        versions["frontend/index.html:badge"] = m_badge.group(1).strip() if m_badge else None
    else:
        versions["frontend/index.html:styles.css"] = None
        versions["frontend/index.html:app.js"] = None
        versions["frontend/index.html:badge"] = None

    manifest_file = root / "manifest.json"
    if manifest_file.exists():
        try:
            data = json.loads(manifest_file.read_text(encoding="utf-8"))
            versions["manifest.json:version"] = str(data.get("version") or "")
        except Exception:
            versions["manifest.json:version"] = None
    else:
        versions["manifest.json:version"] = None

    return versions


def check_sync(root: Path = ROOT) -> tuple[bool, list[str], dict[str, str | None]]:
    versions = collect_versions(root)
    expected = versions.get("VERSION")
    errors: list[str] = []

    if not expected or not SEMVER_RE.match(expected):
        errors.append(f"Invalid or missing root VERSION: {expected!r}")

    for source, val in versions.items():
        if val != expected:
            errors.append(f"{source} = {val!r} (expected {expected!r})")

    return len(errors) == 0, errors, versions


def main() -> int:
    ok, errors, versions = check_sync(ROOT)
    print(f"Expected VERSION: {versions.get('VERSION')}")
    for src, val in versions.items():
        mark = "OK" if val == versions.get("VERSION") else "MISMATCH"
        print(f"  [{mark}] {src}: {val}")
    if not ok:
        print("\nVersion sync check FAILED:")
        for err in errors:
            print(f"  - {err}")
        return 1
    print("\nVersion sync check PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

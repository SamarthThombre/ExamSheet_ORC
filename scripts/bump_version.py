"""
scripts/bump_version.py: Atomically bump ExamScan version across VERSION,
app/config.py, packaging/ExamScanInstaller.iss, frontend/index.html, and
optionally regenerate both frozen code manifests.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")


def replace_exact_regex(path: Path, pattern: str, replacement: str, label: str) -> None:
    text = path.read_text(encoding="utf-8")
    new_text, count = re.subn(pattern, replacement, text, count=1)
    if count != 1:
        raise RuntimeError(f"Expected 1 match for {label} in {path}, found {count}")
    path.write_text(new_text, encoding="utf-8", newline="\n")


def bump_version(new_version: str, root: Path = ROOT, regenerate_manifests: bool = True) -> None:
    new_version = new_version.strip().lstrip("v")
    if not SEMVER_RE.match(new_version):
        raise ValueError(f"Invalid semantic version: {new_version!r}")

    (root / "VERSION").write_text(f"{new_version}\n", encoding="utf-8", newline="\n")

    replace_exact_regex(
        root / "app" / "config.py",
        r'(APP_VERSION\s*:\s*str\s*=\s*")[^"]+(")',
        rf'\g<1>{new_version}\2',
        "APP_VERSION",
    )

    replace_exact_regex(
        root / "packaging" / "ExamScanInstaller.iss",
        r'(#define\s+AppVersion\s+")[^"]+(")',
        rf'\g<1>{new_version}\2',
        "AppVersion",
    )

    html_path = root / "frontend" / "index.html"
    replace_exact_regex(
        html_path,
        r'(styles\.css\?v=)[^"\']+',
        rf'\g<1>{new_version}',
        "styles.css?v=",
    )
    replace_exact_regex(
        html_path,
        r'(<span class="brand-version-badge font-mono">)v[^<]+(</span>)',
        rf'\g<1>v{new_version}\2',
        "brand-version-badge",
    )
    replace_exact_regex(
        html_path,
        r'(app\.js\?v=)[^"\']+',
        rf'\g<1>{new_version}',
        "app.js?v=",
    )

    if regenerate_manifests:
        for script_rel in (
            Path("experiments/m7b/make_manifest.py"),
            Path("experiments/deploy2c/make_manifest.py"),
        ):
            script_path = root / script_rel
            res = subprocess.run([sys.executable, str(script_path)], cwd=str(root), check=False)
            if res.returncode != 0:
                raise RuntimeError(f"Manifest script failed: {script_rel} (exit {res.returncode})")


def main() -> int:
    parser = argparse.ArgumentParser(description="Bump ExamScan version across all tracked files.")
    parser.add_argument("version", help="New semantic version (e.g. 2.2.1)")
    parser.add_argument(
        "--skip-manifests",
        action="store_true",
        help="Skip regenerating experiments/m7b/manifest.json and manifest.json",
    )
    args = parser.parse_args()

    bump_version(args.version, ROOT, regenerate_manifests=not args.skip_manifests)

    from scripts.check_version_sync import check_sync

    ok, errors, versions = check_sync(ROOT)
    if not ok:
        print("Version bump completed with sync errors:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(f"Successfully bumped ExamScan to {versions['VERSION']}.")
    print("Remember to update CHANGELOG.md and verify `python scripts/run_ci.py`.")
    return 0


if __name__ == "__main__":
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    raise SystemExit(main())

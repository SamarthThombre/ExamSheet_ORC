"""
scripts/generate_release_metadata.py:
Generates SHA256SUMS.txt and latest.json alongside built Windows installer
artifacts for GitHub Releases and ExamScan Desktop's update checker.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPO = "SamarthThombre/ExamSheet_ORC"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_changelog_notes(changelog_path: Path, version: str) -> list[str]:
    if not changelog_path.exists():
        return []
    text = changelog_path.read_text(encoding="utf-8")
    # Match section header like `## [2.2.1]` up to the next `## [` heading or EOF
    pattern = re.compile(
        rf"^##\s+\[{re.escape(version)}\][^\n]*\n(.*?)(?=^##\s+\[|\Z)",
        re.MULTILINE | re.DOTALL,
    )
    m = pattern.search(text)
    if not m:
        return []
    notes: list[str] = []
    for raw_line in m.group(1).splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("- ") or line.startswith("* "):
            notes.append(line[2:].strip())
        elif line.startswith("### "):
            notes.append(line[4:].strip())
    return notes


def build_latest_metadata(
    version: str,
    installer_path: Path,
    repo: str = DEFAULT_REPO,
    changelog_path: Path = ROOT / "CHANGELOG.md",
    min_supported_version: str = "2.0.0",
    platform_key: str = "windows",
) -> dict:
    version = version.strip().lstrip("v")
    tag = f"v{version}"
    digest = sha256_file(installer_path)
    size_bytes = installer_path.stat().st_size
    filename = installer_path.name
    download_url = f"https://github.com/{repo}/releases/download/{tag}/{filename}"
    notes = extract_changelog_notes(changelog_path, version)
    if not notes:
        notes = [f"ExamScan Desktop {tag} maintenance release."]

    platform_entry = {
        "url": download_url,
        "filename": filename,
        "sha256": digest,
        "size_bytes": size_bytes,
    }
    platforms = {platform_key: platform_entry}
    if platform_key.startswith("darwin"):
        platforms["darwin"] = platform_entry

    return {
        "version": version,
        "tag": tag,
        "published_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "min_supported_version": min_supported_version,
        "installer_url": download_url,
        "installer_filename": filename,
        "sha256": digest,
        "size_bytes": size_bytes,
        "release_notes": notes,
        "platforms": platforms,
    }


def write_release_metadata(
    version: str,
    installer_path: Path,
    out_dir: Path | None = None,
    repo: str = DEFAULT_REPO,
    changelog_path: Path = ROOT / "CHANGELOG.md",
    platform_key: str = "windows",
    out_prefix: str = "",
) -> tuple[Path, Path]:
    dest_dir = out_dir or installer_path.parent
    dest_dir.mkdir(parents=True, exist_ok=True)
    meta = build_latest_metadata(
        version=version,
        installer_path=installer_path,
        repo=repo,
        changelog_path=changelog_path,
        platform_key=platform_key,
    )
    suffix = f"-{out_prefix.strip('-')}" if out_prefix.strip("-") else ""
    latest_path = dest_dir / f"latest{suffix}.json"
    latest_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    sums_path = dest_dir / f"SHA256SUMS{suffix}.txt"
    sums_path.write_text(f"{meta['sha256']}  {installer_path.name}\n", encoding="utf-8")
    return latest_path, sums_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate release metadata JSON and SHA256SUMS for release")
    parser.add_argument("--version", default=None, help="Version string (defaults to VERSION file)")
    parser.add_argument("--installer", required=True, help="Path to built installer (.exe or .dmg)")
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub owner/repo slug")
    parser.add_argument("--out-dir", default=None, help="Output directory (defaults to installer folder)")
    parser.add_argument("--platform", default="windows", help="Platform key (windows, darwin-arm64, darwin-x86_64)")
    parser.add_argument("--out-prefix", default="", help="Optional output suffix (e.g. macos -> latest-macos.json)")
    args = parser.parse_args()

    version = (args.version or (ROOT / "VERSION").read_text(encoding="utf-8")).strip().lstrip("v")
    installer = Path(args.installer).resolve()
    if not installer.exists():
        raise FileNotFoundError(f"Installer not found: {installer}")

    out_dir = Path(args.out_dir).resolve() if args.out_dir else installer.parent
    latest_path, sums_path = write_release_metadata(
        version=version,
        installer_path=installer,
        out_dir=out_dir,
        repo=args.repo,
        platform_key=args.platform,
        out_prefix=args.out_prefix,
    )
    print(f"Wrote {latest_path}")
    print(f"Wrote {sums_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

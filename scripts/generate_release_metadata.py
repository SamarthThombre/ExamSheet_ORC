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


def build_multi_asset_metadata(
    version: str,
    assets: list[tuple[str, Path]],
    repo: str = DEFAULT_REPO,
    changelog_path: Path = ROOT / "CHANGELOG.md",
    min_supported_version: str = "2.0.0",
) -> dict:
    if not assets:
        raise ValueError("At least one (platform_key, asset_path) pair is required.")
    version = version.strip().lstrip("v")
    tag = f"v{version}"
    notes = extract_changelog_notes(changelog_path, version)
    if not notes:
        notes = [f"ExamScan Desktop {tag} maintenance release."]

    platforms: dict[str, dict] = {}
    first_entry: dict | None = None
    for platform_key, asset_path in assets:
        digest = sha256_file(asset_path)
        size_bytes = asset_path.stat().st_size
        filename = asset_path.name
        download_url = f"https://github.com/{repo}/releases/download/{tag}/{filename}"
        entry = {
            "url": download_url,
            "filename": filename,
            "sha256": digest,
            "size_bytes": size_bytes,
        }
        platforms[platform_key] = entry
        if first_entry is None:
            first_entry = entry

    assert first_entry is not None
    return {
        "version": version,
        "tag": tag,
        "published_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "min_supported_version": min_supported_version,
        "installer_url": first_entry["url"],
        "installer_filename": first_entry["filename"],
        "sha256": first_entry["sha256"],
        "size_bytes": first_entry["size_bytes"],
        "release_notes": notes,
        "platforms": platforms,
    }


def build_latest_metadata(
    version: str,
    installer_path: Path,
    repo: str = DEFAULT_REPO,
    changelog_path: Path = ROOT / "CHANGELOG.md",
    min_supported_version: str = "2.0.0",
    platform_key: str = "windows",
) -> dict:
    return build_multi_asset_metadata(
        version=version,
        assets=[(platform_key, installer_path)],
        repo=repo,
        changelog_path=changelog_path,
        min_supported_version=min_supported_version,
    )


def write_release_metadata(
    version: str,
    installer_path: Path | None = None,
    out_dir: Path | None = None,
    repo: str = DEFAULT_REPO,
    changelog_path: Path = ROOT / "CHANGELOG.md",
    platform_key: str = "windows",
    out_prefix: str = "",
    assets: list[tuple[str, Path]] | None = None,
) -> tuple[Path, Path]:
    resolved_assets = list(assets or [])
    if installer_path is not None and not resolved_assets:
        resolved_assets = [(platform_key, installer_path)]
    if not resolved_assets:
        raise ValueError("Provide either installer_path or non-empty assets list.")

    dest_dir = out_dir or resolved_assets[0][1].parent
    dest_dir.mkdir(parents=True, exist_ok=True)
    meta = build_multi_asset_metadata(
        version=version,
        assets=resolved_assets,
        repo=repo,
        changelog_path=changelog_path,
    )
    suffix = f"-{out_prefix.strip('-')}" if out_prefix.strip("-") else ""
    latest_path = dest_dir / f"latest{suffix}.json"
    latest_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    sums_lines = [
        f"{meta['platforms'][pk]['sha256']}  {meta['platforms'][pk]['filename']}\n"
        for pk, _ in resolved_assets
    ]
    sums_path = dest_dir / f"SHA256SUMS{suffix}.txt"
    sums_path.write_text("".join(sums_lines), encoding="utf-8")
    return latest_path, sums_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate release metadata JSON and SHA256SUMS for release")
    parser.add_argument("--version", default=None, help="Version string (defaults to VERSION file)")
    parser.add_argument("--installer", default=None, help="Path to single built installer (.exe or .dmg)")
    parser.add_argument(
        "--asset",
        action="append",
        default=[],
        help="Repeatable PLATFORM=PATH pair (e.g. --asset darwin-arm64=path.dmg --asset darwin-x86_64=path.dmg)",
    )
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub owner/repo slug")
    parser.add_argument("--out-dir", default=None, help="Output directory (defaults to first installer folder)")
    parser.add_argument("--platform", default="windows", help="Platform key for --installer mode")
    parser.add_argument("--out-prefix", default="", help="Optional output suffix (e.g. macos -> latest-macos.json)")
    args = parser.parse_args()

    version = (args.version or (ROOT / "VERSION").read_text(encoding="utf-8")).strip().lstrip("v")
    parsed_assets: list[tuple[str, Path]] = []
    for raw_pair in args.asset:
        if "=" not in raw_pair:
            raise ValueError(f"Invalid --asset '{raw_pair}'; expected PLATFORM=PATH")
        pk, p_str = raw_pair.split("=", 1)
        p = Path(p_str).resolve()
        if not p.exists():
            raise FileNotFoundError(f"Asset not found for {pk}: {p}")
        parsed_assets.append((pk.strip(), p))

    if args.installer:
        inst = Path(args.installer).resolve()
        if not inst.exists():
            raise FileNotFoundError(f"Installer not found: {inst}")
        parsed_assets.append((args.platform, inst))

    if not parsed_assets:
        raise ValueError("Must supply --installer or one/more --asset PLATFORM=PATH options.")

    out_dir = Path(args.out_dir).resolve() if args.out_dir else parsed_assets[0][1].parent
    latest_path, sums_path = write_release_metadata(
        version=version,
        out_dir=out_dir,
        repo=args.repo,
        out_prefix=args.out_prefix,
        assets=parsed_assets,
    )
    print(f"Wrote {latest_path}")
    print(f"Wrote {sums_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

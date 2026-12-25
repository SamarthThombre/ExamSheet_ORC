"""
scripts/check_no_bloat.py: Structural integrity, Format-1-only, color-agnostic,
and manifest tamper-detection guard run by CI.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

REMOVED_PATHS = [
    "ocr",
    "tests",
    "configs/formats/format_v2.yaml",
    "app/services/ocr_service.py",
    "scripts/run_ocr.py",
    "scripts/reextract_format_v2_fallbacks.py",
    "ocr_v2/assets/tmpl_gt_b.png",
    "ocr_v2/assets/tmpl_hdr_b.png",
    "ocr_v2/assets/tmpl_title_b.png",
    "ocr_v2/templates/tmpl_gt_b.png",
    "ocr_v2/templates/tmpl_subj_b_left.png",
    "ocr_v2/templates/tmpl_subj_b_right.png",
    "ocr_v2/formats.py",
    "ocr_v2/assets/tmpl_crest_a.png",
]

# Modules where color-channel masks must never appear
COLOR_FREE_FILES = [
    "ocr_v2/normalise.py",
    "ocr_v2/fields.py",
    "ocr_v2/table.py",
]

FORBIDDEN_COLOR_PATTERNS = [
    re.compile(r"\[\s*:\s*,\s*:\s*,\s*2\s*\]"),
    re.compile(r"1\.15\s*\*\s*[gb]\b"),
    re.compile(r"r\s*>\s*100\s*&\s*r\s*>"),
]


TEXT_EXTS = {".py", ".yaml", ".yml", ".json", ".txt", ".sh", ".md", ".js", ".html", ".css", ""}


def _sha256(path: Path) -> str:
    if path.suffix.lower() in TEXT_EXTS:
        data = path.read_bytes().replace(b"\r\n", b"\n")
        return hashlib.sha256(data).hexdigest()
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_manifest_integrity(manifest_path: Path) -> list[str]:
    errs: list[str] = []
    if not manifest_path.exists():
        return ["manifest.json not found"]
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = data.get("files", {})
    if not isinstance(files, dict) or not files:
        return ["manifest.json has empty files map"]
    if data.get("file_count") != len(files):
        errs.append(f"file_count mismatch: {data.get('file_count')} != {len(files)}")

    canonical = json.dumps(files, sort_keys=True, separators=(",", ":")).encode("utf-8")
    expected_mhash = hashlib.sha256(canonical).hexdigest()
    if data.get("manifest_hash") != expected_mhash:
        errs.append(f"manifest_hash mismatch: {data.get('manifest_hash')} != {expected_mhash}")

    for rel, expected_sha in files.items():
        fp = ROOT / rel
        if not fp.exists():
            errs.append(f"Missing manifest file: {rel}")
            continue
        actual_sha = _sha256(fp)
        if actual_sha != expected_sha:
            errs.append(f"SHA-256 tamper/drift for {rel}: expected {expected_sha[:12]}..., got {actual_sha[:12]}...")
    return errs


def main() -> int:
    errors: list[str] = []

    # 1. Verify legacy & Format B files stay removed
    for rel in REMOVED_PATHS:
        if (ROOT / rel).exists():
            errors.append(f"Removed legacy/Format-B path still exists: {rel}")

    # 2. Verify only 1 format config YAML exists
    fmt_yamls = list((ROOT / "configs" / "formats").glob("*.yaml"))
    if [p.name for p in fmt_yamls] != ["format_original.yaml"]:
        errors.append(f"Expected only format_original.yaml in configs/formats, got {[p.name for p in fmt_yamls]}")

    # 3. Verify zero color masks in localization/detection/cropping modules
    for rel in COLOR_FREE_FILES:
        fp = ROOT / rel
        text = fp.read_text(encoding="utf-8")
        for pat in FORBIDDEN_COLOR_PATTERNS:
            for idx, line in enumerate(text.splitlines(), 1):
                if line.strip().startswith("#"):
                    continue
                if pat.search(line):
                    errors.append(f"Forbidden color-mask heuristic in {rel}:{idx}: {line.strip()}")

    # 4. Manifest tamper check (root manifest.json + models/manifest.json)
    errors.extend(verify_manifest_integrity(ROOT / "manifest.json"))

    models_manifest = ROOT / "models" / "manifest.json"
    if not models_manifest.exists():
        errors.append("models/manifest.json not found")
    else:
        mm = json.loads(models_manifest.read_text(encoding="utf-8"))
        for section in ("models", "configs"):
            for rel, meta in (mm.get(section) or {}).items():
                if "format_v2" in rel:
                    errors.append(f"Stale format_v2 entry in models/manifest.json: {rel}")
                    continue
                fp = ROOT / rel
                if not fp.exists():
                    errors.append(f"Missing models/manifest.json file: {rel}")
                    continue
                actual_sha = _sha256(fp)
                if actual_sha != meta.get("sha256"):
                    errors.append(f"models/manifest.json SHA-256 drift for {rel}")

    if errors:
        print("NO-BLOAT / INTEGRITY CHECK FAILED:")
        for e in errors:
            print(f"  - {e}")
        return 1

    print("PASSED: Single-format bloat removal, zero color masks, and manifest integrity verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

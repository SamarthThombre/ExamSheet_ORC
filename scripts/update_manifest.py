"""
scripts/update_manifest.py: Rebuilds manifest.json deterministically from the
streamlined Format 1 production file tree in examscan_format1_v3.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


TEXT_EXTS = {".py", ".yaml", ".yml", ".json", ".txt", ".sh", ".md", ".js", ".html", ".css", ""}


def sha256_file(path: Path) -> str:
    if path.suffix.lower() in TEXT_EXTS:
        data = path.read_bytes().replace(b"\r\n", b"\n")
        return hashlib.sha256(data).hexdigest()
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def collect_production_files(root: Path = ROOT) -> list[Path]:
    candidates: list[Path] = []
    for folder in ("app", "ocr_v2"):
        for p in sorted((root / folder).rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                if p.suffix in {".py", ".png", ".json"}:
                    candidates.append(p)
    for rel in (
        "configs/classes.txt",
        "configs/data.yaml",
        "configs/formats/format_original.yaml",
        "models/PP-OCRv6_medium_rec_onnx/inference.onnx",
        "models/manifest.json",
        "requirements-prod.txt",
        "Dockerfile",
        "VERSION",
    ):
        p = root / rel
        if p.exists() and p.is_file():
            candidates.append(p)
    return sorted(set(candidates), key=lambda x: x.relative_to(root).as_posix())


def update_models_manifest(root: Path = ROOT) -> None:
    ver = (root / "VERSION").read_text(encoding="utf-8").strip()
    model_rel = "models/PP-OCRv6_medium_rec_onnx/inference.onnx"
    cfg_rels = [
        "ocr_v2/assets/character_dict.json",
        "configs/formats/format_original.yaml",
    ]
    models_map = {}
    if (root / model_rel).is_file():
        models_map[model_rel] = {
            "sha256": sha256_file(root / model_rel),
            "size": (root / model_rel).stat().st_size,
        }
    configs_map = {}
    for rel in cfg_rels:
        p = root / rel
        if p.is_file():
            configs_map[rel] = {
                "sha256": sha256_file(p),
                "size": p.stat().st_size,
            }
    canonical_models = json.dumps({"models": models_map, "configs": configs_map}, sort_keys=True, separators=(",", ":")).encode("utf-8")
    mm_hash = hashlib.sha256(canonical_models).hexdigest()
    mm_payload = {
        "version": ver,
        "models": models_map,
        "configs": configs_map,
        "manifest_hash": mm_hash,
    }
    (root / "models" / "manifest.json").write_text(json.dumps(mm_payload, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    update_models_manifest(ROOT)
    files_map: dict[str, str] = {}
    for p in collect_production_files(ROOT):
        rel = p.relative_to(ROOT).as_posix()
        files_map[rel] = sha256_file(p)

    canonical_payload = json.dumps(files_map, sort_keys=True, separators=(",", ":")).encode("utf-8")
    manifest_hash = hashlib.sha256(canonical_payload).hexdigest()

    manifest = {
        "milestone": "FORMAT1_STREAMLINED_V3",
        "version": ver,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "manifest_hash": manifest_hash,
        "file_count": len(files_map),
        "files": files_map,
    }
    (ROOT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Updated manifest.json: version={ver}, file_count={len(files_map)}, manifest_hash={manifest_hash}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

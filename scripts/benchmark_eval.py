"""
scripts/benchmark_eval.py: Reproducible Before-vs-After benchmark & accuracy evaluator
for Format 1 (format_original) cover-sheet extraction in examscan_format1_v3.

Usage:
    python scripts/benchmark_eval.py --output reports/baseline_before.json
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import cv2
import numpy as np
import onnxruntime as ort

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.routers_v2 import get_pipeline, process_sheet_bytes


MCA_2026_GT = {
    "mca_01_0801CA241099.jpg": {
        "enrolment": "0801CA241099",
        "subject_code": ["CT20005", "CT20004"],
        "q_marks": [10.0, 11.5, 8.0, 8.0, 5.5],
        "grand_total": None,  # Blank box on cover sheet
    },
    "mca_02_0801CA241075.jpg": {
        "enrolment": "0801CA241075",
        "subject_code": "CT20005",
        "q_marks": [7.5, 5.5, 5.5, 6.0, 4.5],
        "grand_total": 29,
    },
    "mca_03_0801CA241111.jpg": {
        "enrolment": "0801CA241111",
        "subject_code": "CT20005",
        "q_marks": [10.5, 7.5, 7.0, 8.0, 5.5],
        "grand_total": 39,
    },
    "mca_04_0801CA241048.jpg": {
        "enrolment": "0801CA241048",
        "subject_code": "CT20005",
        "q_marks": [9.0, 8.0, 7.5, 8.5, 12.5],
        "grand_total": 45,
    },
}


def _eval_mark(s: str) -> Optional[float]:
    s = str(s or "").strip()
    if not s or s.lower() in {"none", "nan", "-"}:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?(?:\+\d+(?:\.\d+)?)*", s):
        return float(sum(float(p) for p in s.split("+")))
    return None


def _count_loc(folder: Path) -> Dict[str, Any]:
    if not folder.exists():
        return {"exists": False, "files": 0, "loc": 0}
    files = 0
    loc = 0
    for p in folder.rglob("*.py"):
        if "__pycache__" in p.parts:
            continue
        files += 1
        loc += len(p.read_text(encoding="utf-8", errors="ignore").splitlines())
    return {"exists": True, "files": files, "loc": loc}


def _load_tune_gt(limit_step: int = 3) -> List[Dict[str, Any]]:
    splits = json.loads((ROOT / "data" / "splits" / "benchmark_a_splits.json").read_text(encoding="utf-8"))
    tune_names = splits["tune_images"][::limit_step]
    gt_map: Dict[str, Dict[str, str]] = {}
    with open(ROOT / "data" / "canonical_labels.csv", "r", encoding="utf-8", errors="replace") as f:
        reader = csv.reader(f)
        header = [c.strip() for c in next(reader)]
        for row in reader:
            if not row:
                continue
            rec = {header[i]: row[i].strip() if i < len(row) else "" for i in range(len(header))}
            gt_map[rec["image_filename"]] = rec

    rows = []
    for fn in tune_names:
        img_p = ROOT / "data" / "raw" / "images" / fn
        if not img_p.exists():
            img_p = ROOT / "data" / fn
        if not img_p.exists() or fn not in gt_map:
            continue
        g = gt_map[fn]
        rows.append({
            "filename": fn,
            "path": img_p,
            "enrolment": g["enrollment_no"],
            "subject_code": g["subject_code"],
            "grand_total": int(round(float(g.get("grand_total") or g.get("total_marks") or 0))),
            "q_marks": [_eval_mark(g.get(f"q{i}", "")) for i in range(1, 6)],
        })
    return rows


def _encode_png(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def _recolor_red_to_blue(bgr: np.ndarray) -> np.ndarray:
    """Replaces saturated red printed grid/boxes with royal blue to verify color-agnostic layout detection."""
    out = bgr.copy()
    b = out[:, :, 0].astype(np.int16)
    g = out[:, :, 1].astype(np.int16)
    r = out[:, :, 2].astype(np.int16)
    red_mask = (r > 95) & (r > 1.2 * g) & (r > 1.2 * b)
    out[red_mask, 0] = np.clip(r[red_mask], 0, 255).astype(np.uint8)  # Blue channel gets red intensity
    out[red_mask, 1] = np.clip(g[red_mask] // 2 + 15, 0, 255).astype(np.uint8)
    out[red_mask, 2] = np.clip(b[red_mask] // 2 + 10, 0, 255).astype(np.uint8)
    return out


class ORTCounter:
    def __init__(self) -> None:
        self.calls = 0
        self.crops = 0
        self._orig_run = ort.InferenceSession.run

    def __enter__(self) -> "ORTCounter":
        counter = self

        def wrapped_run(sess, output_names, input_feed, run_options=None):
            counter.calls += 1
            for val in input_feed.values():
                if hasattr(val, "shape") and len(val.shape) >= 1:
                    counter.crops += int(val.shape[0])
                    break
            return counter._orig_run(sess, output_names, input_feed, run_options)

        ort.InferenceSession.run = wrapped_run
        return self

    def __exit__(self, *args: Any) -> None:
        ort.InferenceSession.run = self._orig_run

    def reset(self) -> None:
        self.calls = 0
        self.crops = 0


def _score_sheet(pred: Dict[str, Any], gt: Dict[str, Any]) -> Dict[str, Any]:
    pred_fmt = pred.get("format_id")
    pred_enrol = (pred.get("enrolment") or {}).get("value")
    pred_subj = (pred.get("subject_code") or {}).get("value")
    pred_tot = (pred.get("total_marks") or {}).get("value")
    pred_q = [q.get("value") for q in (pred.get("q_marks") or [])]

    q_total = 0
    q_correct = 0
    if len(pred_q) == 5 and gt.get("q_marks"):
        for pv, gv in zip(pred_q, gt["q_marks"]):
            if gv is not None:
                q_total += 1
                if pv is not None and abs(float(pv) - float(gv)) < 1e-3:
                    q_correct += 1

    gt_subj = gt["subject_code"]
    subj_ok = (pred_subj in gt_subj) if isinstance(gt_subj, (list, tuple, set)) else (pred_subj == gt_subj)

    return {
        "filename": gt["filename"],
        "format_id": pred_fmt,
        "format_ok": pred_fmt == "format_original",
        "enrolment_pred": pred_enrol,
        "enrolment_ok": pred_enrol == gt["enrolment"],
        "subject_pred": pred_subj,
        "subject_ok": subj_ok,
        "total_pred": pred_tot,
        "total_ok": (pred_tot == gt["grand_total"]) if gt["grand_total"] is not None else (pred_tot is None),
        "q_correct": q_correct,
        "q_total": q_total,
        "latency_ms": pred.get("latency_ms", {}),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", required=True)
    args = ap.parse_args()

    out_path = ROOT / args.output
    out_path.parent.mkdir(parents=True, exist_ok=True)

    pipeline = get_pipeline()
    tune_rows = _load_tune_gt(limit_step=3)

    # Warm-up 1 sheet so cold ONNX session init does not skew timings
    if tune_rows:
        _ = process_sheet_bytes(
            tune_rows[0]["path"].read_bytes(),
            tune_rows[0]["filename"],
            pipeline,
            extract_total_marks=True,
            extract_question_marks=True,
        )

    counter = ORTCounter()
    with counter:
        # 1. Tune subset (34 sheets across quartiles)
        tune_results: List[Dict[str, Any]] = []
        stage_sums: Dict[str, float] = {}
        ort_calls_per_sheet: List[int] = []
        ort_crops_per_sheet: List[int] = []

        for gt in tune_rows:
            counter.reset()
            raw_bytes = gt["path"].read_bytes()
            t0 = time.perf_counter()
            pred = process_sheet_bytes(
                raw_bytes,
                gt["filename"],
                pipeline,
                extract_total_marks=True,
                extract_question_marks=True,
            )
            wall_ms = (time.perf_counter() - t0) * 1000.0
            sc = _score_sheet(pred, gt)
            sc["wall_ms"] = round(wall_ms, 2)
            sc["ort_calls"] = counter.calls
            sc["ort_crops"] = counter.crops
            tune_results.append(sc)
            ort_calls_per_sheet.append(counter.calls)
            ort_crops_per_sheet.append(counter.crops)
            for k, v in (pred.get("latency_ms") or {}).items():
                if isinstance(v, (int, float)):
                    stage_sums[k] = stage_sums.get(k, 0.0) + float(v)

        n_tune = max(1, len(tune_results))
        q_tot_all = sum(r["q_total"] for r in tune_results)
        q_ok_all = sum(r["q_correct"] for r in tune_results)

        tune_summary = {
            "count": len(tune_results),
            "format_accuracy": round(sum(1 for r in tune_results if r["format_ok"]) / n_tune, 4),
            "enrolment_accuracy": round(sum(1 for r in tune_results if r["enrolment_ok"]) / n_tune, 4),
            "subject_accuracy": round(sum(1 for r in tune_results if r["subject_ok"]) / n_tune, 4),
            "grand_total_accuracy": round(sum(1 for r in tune_results if r["total_ok"]) / n_tune, 4),
            "q_cell_accuracy": round(q_ok_all / max(1, q_tot_all), 4),
            "avg_wall_ms": round(sum(r["wall_ms"] for r in tune_results) / n_tune, 2),
            "p95_wall_ms": round(float(np.percentile([r["wall_ms"] for r in tune_results], 95)), 2),
            "avg_ort_calls": round(sum(ort_calls_per_sheet) / n_tune, 2),
            "avg_ort_crops": round(sum(ort_crops_per_sheet) / n_tune, 2),
            "avg_stage_ms": {k: round(v / n_tune, 2) for k, v in stage_sums.items()},
        }

        # 2. Color-agnostic variants on first 5 tune sheets
        color_variants = {"grayscale": [], "bw_otsu": [], "blue_ink": [], "rot180": []}
        for gt in tune_rows[:5]:
            bgr = cv2.imread(str(gt["path"]))
            gray_3 = cv2.cvtColor(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
            _, bw = cv2.threshold(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            bw_3 = cv2.cvtColor(bw, cv2.COLOR_GRAY2BGR)
            blue_3 = _recolor_red_to_blue(bgr)
            rot180 = cv2.rotate(bgr, cv2.ROTATE_180)
            for key, var_img in [
                ("grayscale", gray_3),
                ("bw_otsu", bw_3),
                ("blue_ink", blue_3),
                ("rot180", rot180),
            ]:
                pred = process_sheet_bytes(
                    _encode_png(var_img),
                    f"{key}_{gt['filename']}",
                    pipeline,
                    extract_total_marks=True,
                    extract_question_marks=True,
                )
                color_variants[key].append(_score_sheet(pred, gt))

        variant_summary = {}
        for key, items in color_variants.items():
            ni = max(1, len(items))
            qt = sum(r["q_total"] for r in items)
            qo = sum(r["q_correct"] for r in items)
            variant_summary[key] = {
                "count": len(items),
                "format_accuracy": round(sum(1 for r in items if r["format_ok"]) / ni, 4),
                "enrolment_accuracy": round(sum(1 for r in items if r["enrolment_ok"]) / ni, 4),
                "subject_accuracy": round(sum(1 for r in items if r["subject_ok"]) / ni, 4),
                "grand_total_accuracy": round(sum(1 for r in items if r["total_ok"]) / ni, 4),
                "q_cell_accuracy": round(qo / max(1, qt), 4),
            }

        # 3. 2026 M.C.A. real photos (black-ink cover sheets)
        mca_results = []
        mca_dir = ROOT / "tests_v2" / "fixtures" / "mca_2026"
        for fn, gt in sorted(MCA_2026_GT.items()):
            p = mca_dir / fn
            if not p.exists():
                continue
            counter.reset()
            t0 = time.perf_counter()
            pred = process_sheet_bytes(
                p.read_bytes(),
                fn,
                pipeline,
                extract_total_marks=True,
                extract_question_marks=True,
            )
            wall_ms = (time.perf_counter() - t0) * 1000.0
            row_gt = {"filename": fn, **gt}
            sc = _score_sheet(pred, row_gt)
            sc["wall_ms"] = round(wall_ms, 2)
            sc["ort_calls"] = counter.calls
            sc["ort_crops"] = counter.crops
            sc["review_reasons"] = pred.get("review_reasons", [])
            mca_results.append(sc)

        nm = max(1, len(mca_results))
        qm_tot = sum(r["q_total"] for r in mca_results)
        qm_ok = sum(r["q_correct"] for r in mca_results)
        mca_summary = {
            "count": len(mca_results),
            "format_accuracy": round(sum(1 for r in mca_results if r["format_ok"]) / nm, 4),
            "enrolment_accuracy": round(sum(1 for r in mca_results if r["enrolment_ok"]) / nm, 4),
            "subject_accuracy": round(sum(1 for r in mca_results if r["subject_ok"]) / nm, 4),
            "grand_total_accuracy": round(sum(1 for r in mca_results if r["total_ok"]) / nm, 4),
            "q_cell_accuracy": round(qm_ok / max(1, qm_tot), 4),
            "avg_wall_ms": round(sum(r["wall_ms"] for r in mca_results) / nm, 2),
            "sheets": mca_results,
        }

        # 4. Negative controls (must all be UNKNOWN)
        neg_cases = {}
        blank = np.full((2200, 1600, 3), 255, dtype=np.uint8)
        dark = np.full((2200, 1600, 3), 10, dtype=np.uint8)
        rng = np.random.default_rng(42)
        noise = rng.integers(0, 256, size=(2200, 1600, 3), dtype=np.uint8)
        sample_bgr = cv2.imread(str(tune_rows[0]["path"]))
        rot90 = cv2.rotate(sample_bgr, cv2.ROTATE_90_CLOCKWISE)
        for name, img in [("blank_white", blank), ("solid_dark", dark), ("random_noise", noise), ("rotated_90", rot90)]:
            pred = process_sheet_bytes(_encode_png(img), f"{name}.png", pipeline)
            neg_cases[name] = pred.get("format_id")

    code_stats = {
        "ocr": _count_loc(ROOT / "ocr"),
        "ocr_v2": _count_loc(ROOT / "ocr_v2"),
        "app": _count_loc(ROOT / "app"),
        "tests": _count_loc(ROOT / "tests"),
        "tests_v2": _count_loc(ROOT / "tests_v2"),
        "format_configs": len(list((ROOT / "configs" / "formats").glob("*.yaml"))),
        "templates_and_assets": (
            len(list((ROOT / "ocr_v2" / "templates").glob("*.png")))
            + len(list((ROOT / "ocr_v2" / "assets").glob("*.png")))
        ),
    }

    payload = {
        "code_stats": code_stats,
        "tune_subset": tune_summary,
        "color_variants": variant_summary,
        "mca_2026_photos": mca_summary,
        "negative_controls": neg_cases,
        "negative_all_unknown": all(v == "UNKNOWN" for v in neg_cases.values()),
    }
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""
tests_v2/test_format1_mca2026_and_streamline.py:
Comprehensive validation tests for the streamlined Format 1 pipeline:
1. Real 2026 M.C.A. black-ink cover sheet photos (mca_01..mca_04) with red examiner marks.
2. Color-agnostic invariance across grayscale, B&W Otsu, and blue-ink recolored forms.
3. 180-deg upside-down scan recovery across Format 1 sheets.
4. Dynamic batch enrollment year & branch normalisation + slash subject codes + general batch consensus.
5. Consolidated ONNX execution limit (<= 2 InferenceSession.run calls per full sheet).
6. Anti-bloat, zero-color-mask, and manifest tamper-detection verification.
"""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort
import pytest

from app.routers_v2 import get_pipeline, process_sheet_bytes
from ocr_v2.batch import BatchSubjectCodeConsensus
from ocr_v2.reader import fix_enrollment_no, parse_subject_code_shape_grammar
from scripts.check_no_bloat import verify_manifest_integrity

ROOT = Path(__file__).resolve().parents[1]
MCA_DIR = ROOT / "tests_v2" / "fixtures" / "mca_2026"


def _encode_png(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def _recolor_red_to_blue(bgr: np.ndarray) -> np.ndarray:
    out = bgr.copy()
    b = out[:, :, 0].astype(np.int16)
    g = out[:, :, 1].astype(np.int16)
    r = out[:, :, 2].astype(np.int16)
    red_mask = (r > 95) & (r > 1.2 * g) & (r > 1.2 * b)
    out[red_mask, 0] = np.clip(r[red_mask], 0, 255).astype(np.uint8)
    out[red_mask, 1] = np.clip(g[red_mask] // 2 + 15, 0, 255).astype(np.uint8)
    out[red_mask, 2] = np.clip(b[red_mask] // 2 + 10, 0, 255).astype(np.uint8)
    return out


# ==============================================================================
# 1. REAL 2026 M.C.A. BLACK-INK PHOTOS (RED Q-MARKS)
# ==============================================================================

@pytest.mark.parametrize(
    "filename,exp_enrol,exp_subj,exp_tot,exp_q,min_q_exact,expect_review",
    [
        ("mca_01_0801CA241099.jpg", "0801CA241099", "CT20005", None, [10.0, 11.5, 8.0, 8.0, 5.5], 5, True),
        ("mca_02_0801CA241075.jpg", "0801CA241075", "CT20005", 29, [7.5, 5.5, 5.5, 6.0, 4.5], 4, True),
        ("mca_03_0801CA241111.jpg", "0801CA241111", "CT20005", 39, [10.5, 7.5, 7.0, 8.0, 5.5], 5, True),
        ("mca_04_0801CA241048.jpg", "0801CA241048", "CT20005", 45, [9.0, 8.0, 7.5, 8.5, 12.5], 4, True),
    ],
)
def test_mca_2026_real_photos_end_to_end(filename, exp_enrol, exp_subj, exp_tot, exp_q, min_q_exact, expect_review):
    img_path = MCA_DIR / filename
    if not img_path.exists():
        pytest.skip(f"M.C.A. fixture missing: {img_path}")

    pipeline = get_pipeline()
    res = process_sheet_bytes(
        img_path.read_bytes(),
        filename,
        pipeline,
        extract_total_marks=True,
        extract_question_marks=True,
    )

    assert res["format_id"] == "format_original"
    assert res["detected_format"] == "format_original"
    assert "PAGE_ROTATED_180_CORRECTED" not in res["alignment"]["review_reasons"]
    assert res["enrolment"]["value"] == exp_enrol
    assert res["subject_code"]["value"] == exp_subj
    assert res["total_marks"]["value"] == exp_tot
    assert res["overall_needs_review"] is expect_review

    got_q = [q.get("value") for q in res["q_marks"]]
    assert len(got_q) == 5
    exact_q = sum(1 for pv, gv in zip(got_q, exp_q) if pv is not None and abs(float(pv) - float(gv)) < 1e-3)
    assert exact_q >= min_q_exact, f"Expected >={min_q_exact}/5 Q cells exact on {filename}, got {got_q} vs {exp_q}"


# ==============================================================================
# 2. COLOR-AGNOSTIC INVARIANCE (GRAYSCALE, B&W OTSU, BLUE-INK)
# ==============================================================================

def test_color_agnostic_grayscale_bw_blue_invariance():
    p = ROOT / "data" / "raw" / "images" / "page_000001.png"
    if not p.exists():
        pytest.skip("data/ benchmark sheet unavailable")

    bgr = cv2.imread(str(p))
    gray_3 = cv2.cvtColor(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    _, bw = cv2.threshold(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    bw_3 = cv2.cvtColor(bw, cv2.COLOR_GRAY2BGR)
    blue_3 = _recolor_red_to_blue(bgr)

    pipeline = get_pipeline()
    for name, img_var in [("gray", gray_3), ("bw_otsu", bw_3), ("blue_ink", blue_3)]:
        res = process_sheet_bytes(
            _encode_png(img_var),
            f"{name}_p1.png",
            pipeline,
            extract_total_marks=True,
            extract_question_marks=True,
        )
        assert res["format_id"] == "format_original", f"{name} failed format detection"
        assert res["enrolment"]["value"] == "0801CA251001", f"{name} failed enrolment: {res['enrolment']}"
        assert res["subject_code"]["value"] == "CT10718", f"{name} failed subject_code: {res['subject_code']}"
        assert res["total_marks"]["value"] == 54, f"{name} failed grand total: {res['total_marks']}"


# ==============================================================================
# 3. 180-DEGREE UPSIDE-DOWN SHEET RECOVERY
# ==============================================================================

def test_rot180_full_extraction_recovery():
    sources = [
        (ROOT / "data" / "raw" / "images" / "page_000001.png", "0801CA251001", "CT10718", 54),
        (MCA_DIR / "mca_04_0801CA241048.jpg", "0801CA241048", "CT20005", 45),
    ]
    available = [(p, e, s, t) for p, e, s, t in sources if p.exists()]
    if not available:
        pytest.skip("Benchmark images unavailable")

    pipeline = get_pipeline()
    for p, exp_e, exp_s, exp_t in available:
        rot180 = cv2.rotate(cv2.imread(str(p)), cv2.ROTATE_180)
        res = process_sheet_bytes(
            _encode_png(rot180),
            f"rot180_{p.name}",
            pipeline,
            extract_total_marks=True,
            extract_question_marks=True,
        )
        assert res["format_id"] == "format_original"
        assert "PAGE_ROTATED_180_CORRECTED" in res["alignment"]["review_reasons"]
        assert res["enrolment"]["value"] == exp_e
        assert res["subject_code"]["value"] == exp_s
        assert res["total_marks"]["value"] == exp_t


# ==============================================================================
# 4. DYNAMIC ENROLMENT YEAR / SLASH SUBJECT / GENERAL BATCH CONSENSUS
# ==============================================================================

def test_dynamic_enrolment_subject_and_batch_generalization():
    # Dynamic cohort years & lookalikes (no hardcoded CA25 overwrite)
    assert fix_enrollment_no("0801CA241099") == "0801CA241099"
    assert fix_enrollment_no("0 8 0 1 C A 241 0 g 9") == "0801CA241099"
    assert fix_enrollment_no("0 8 0 1 < A 2 4 L 1 1 1") == "0801CA241111"
    assert fix_enrollment_no("0801CA251001") == "0801CA251001"
    assert fix_enrollment_no("0801CA261042") == "0801CA261042"
    assert fix_enrollment_no("0801CS241015") == "0801CS241015"
    assert fix_enrollment_no("0801CAL51008") == "0801CA251008"

    # Slash-separated and general departmental subject codes
    assert parse_subject_code_shape_grammar("CT20005/CT20004") == ("CT20005", True)
    assert parse_subject_code_shape_grammar("CS20105") == ("CS20105", True)

    # Batch consensus with no closed known_codes list accepts CT20005
    records = [{"sheet_name": f"mca_{i}", "subject_code": "CT20005"} for i in range(6)]
    vote = BatchSubjectCodeConsensus().compute_consensus(records)
    assert vote.status == "OK"
    assert vote.consensus_code == "CT20005"


# ==============================================================================
# 5. CONSOLIDATED ONNX CALL BUDGET (<= 2 CALLS PER FULL SHEET)
# ==============================================================================

def test_onnx_inference_consolidated_max_two_calls():
    p = ROOT / "data" / "raw" / "images" / "page_000001.png"
    if not p.exists():
        pytest.skip("data/ benchmark sheet unavailable")

    pipeline = get_pipeline()
    call_count = 0
    orig_run = ort.InferenceSession.run

    def counting_run(self, output_names, input_feed, run_options=None):
        nonlocal call_count
        call_count += 1
        return orig_run(self, output_names, input_feed, run_options)

    ort.InferenceSession.run = counting_run
    try:
        res = process_sheet_bytes(
            p.read_bytes(),
            p.name,
            pipeline,
            extract_total_marks=True,
            extract_question_marks=True,
        )
    finally:
        ort.InferenceSession.run = orig_run

    assert res["format_id"] == "format_original"
    assert call_count <= 2, f"Expected <= 2 ORT InferenceSession.run calls per sheet, observed {call_count}"


# ==============================================================================
# 6. MANIFEST INTEGRITY & TAMPER DETECTION
# ==============================================================================

def test_manifest_integrity_and_tamper_detection(tmp_path):
    assert verify_manifest_integrity(ROOT / "manifest.json") == []
    models_manifest = json.loads((ROOT / "models" / "manifest.json").read_text(encoding="utf-8"))
    assert "configs/formats/format_v2.yaml" not in models_manifest.get("configs", {})
    assert "configs/formats/format_original.yaml" in models_manifest.get("configs", {})

    # Simulate tampering one manifest hash and confirm failure is raised
    fake_manifest = tmp_path / "manifest.json"
    data = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    first_key = next(iter(data["files"]))
    data["files"][first_key] = "0" * 64
    fake_manifest.write_text(json.dumps(data), encoding="utf-8")
    errs = verify_manifest_integrity(fake_manifest)
    assert any(first_key in e or "manifest_hash mismatch" in e for e in errs)

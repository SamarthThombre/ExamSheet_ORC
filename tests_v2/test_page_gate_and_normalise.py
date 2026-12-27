"""
tests_v2.test_page_gate_and_normalise: Tests for the FormatDetector-free
PageNormaliser fast pre-gate, single-pass color-agnostic comb detection,
non-cover rejection, and +rot_angle deskew direction.
"""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from ocr_v2.normalise import PageNormaliser


def _draw_synthetic_comb_sheet(
    angle_deg: float = 0.0,
    line_bgr=(20, 20, 220),
    w: int = 1600,
    h: int = 2200,
) -> np.ndarray:
    img = np.full((h, w, 3), 240, dtype=np.uint8)
    cx, cy, bw, bh = int(0.75 * w), int(0.31 * h), 600, 80
    x1, y1 = int(cx - bw / 2), int(cy - bh / 2)
    x2, y2 = int(cx + bw / 2), int(cy + bh / 2)
    cv2.rectangle(img, (x1, y1), (x2, y2), line_bgr, 3)
    cell_w = bw / 12.0
    for i in range(1, 12):
        lx = int(round(x1 + i * cell_w))
        cv2.line(img, (lx, y1), (lx, y2), line_bgr, 2)
    if abs(angle_deg) > 1e-3:
        M = cv2.getRotationMatrix2D((cx, cy), angle_deg, 1.0)
        img = cv2.warpAffine(img, M, (w, h), borderMode=cv2.BORDER_REPLICATE)
    return img


def test_validate_canvas_rejects_blank_dark_and_invalid_aspect():
    norm = PageNormaliser(target_width=1600)

    blank = np.full((1414, 1000, 3), 255, dtype=np.uint8)
    ok_b, _, reasons_b, _ = norm.validate_canvas(blank)
    assert not ok_b and "BLANK_OR_UNIFORM_IMAGE" in reasons_b

    dark = np.full((1414, 1000, 3), 10, dtype=np.uint8)
    ok_d, _, reasons_d, _ = norm.validate_canvas(dark)
    assert not ok_d and "BLANK_OR_UNIFORM_IMAGE" in reasons_d

    landscape = np.full((900, 1400, 3), 210, dtype=np.uint8)
    landscape[100:200, 100:500] = 40
    ok_l, _, reasons_l, _ = norm.validate_canvas(landscape)
    assert not ok_l and any("INVALID_ASPECT_RATIO" in r for r in reasons_l)


@pytest.mark.parametrize(
    "line_bgr",
    [
        (20, 20, 220),    # Red ink
        (30, 30, 30),     # Black ink
        (200, 60, 20),    # Blue ink
        (110, 110, 110),  # Grayscale
    ],
)
def test_single_pass_gate_color_agnostic_comb_sheet(line_bgr):
    norm = PageNormaliser(target_width=1600)
    img = _draw_synthetic_comb_sheet(angle_deg=0.0, line_bgr=line_bgr)
    ok, _, reasons, _ = norm.validate_canvas(img)
    assert ok and not reasons

    res = norm.align_page(img, format_id="format_original", enforce_cover_gate=True)
    assert res.is_valid_cover is True
    assert not res.needs_review
    assert res.comb_v_bars >= 10
    assert res.quality_score >= 0.65


def test_cover_gate_rejects_non_cover_dense_document():
    norm = PageNormaliser(target_width=1600)
    fake = np.full((2200, 1600, 3), 245, dtype=np.uint8)
    for y in range(150, 2000, 70):
        cv2.putText(fake, "ANNUAL REPORT SECTION 2026 DOCUMENT", (120, y), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (20, 20, 20), 2)
    cv2.rectangle(fake, (100, 1100), (1500, 1750), (30, 30, 30), 3)

    res = norm.align_page(fake, format_id="format_original", enforce_cover_gate=True)
    assert res.is_valid_cover is False
    assert "SHEET_NOT_RECOGNISED" in res.review_reasons


@pytest.mark.parametrize("tilt_deg", [-3.0, 3.0])
def test_comb_deskew_corrects_tilt_direction_and_levels_sheet(tilt_deg):
    norm = PageNormaliser(target_width=1600)
    tilted = _draw_synthetic_comb_sheet(angle_deg=tilt_deg, line_bgr=(25, 25, 25))
    res = norm.align_page(tilted, format_id="format_original", enforce_cover_gate=True)
    assert res.is_valid_cover is True

    # Re-detect comb on aligned output: residual tilt must be < 0.6 deg (not doubled!)
    rect_after, _, _ = norm.detect_comb_box(res.image)
    assert rect_after is not None
    raw_ang = rect_after[2]
    res_rot = raw_ang if raw_ang < 45 else raw_ang - 180
    if res_rot > 45:
        res_rot -= 90
    elif res_rot < -45:
        res_rot += 90
    assert abs(res_rot) < 0.6, f"Expected residual skew <0.6 deg for input tilt={tilt_deg}, got {res_rot:.2f}"


def test_normaliser_grayscale_2d_and_tiny_inputs_safe():
    from ocr_v2.fields import crop_subject_code_single_line, extract_total_crop_m7

    norm = PageNormaliser(target_width=1600)
    assert norm.validate_canvas(None)[0] is False
    assert norm.validate_canvas(np.zeros((1, 1), dtype=np.uint8))[0] is False

    g2d = np.full((2200, 1600), 235, dtype=np.uint8)
    cv2.rectangle(g2d, (900, 610), (1500, 690), 20, 3)
    for i in range(1, 12):
        cv2.line(g2d, (900 + i * 50, 610), (900 + i * 50, 690), 20, 2)
    res_g = norm.align_page(g2d, format_id="format_original", enforce_cover_gate=True)
    assert res_g.is_valid_cover is True
    sc_g, _, _, _ = crop_subject_code_single_line(res_g.image, "format_original", comb_box=res_g.comb_box)
    assert sc_g is not None and sc_g.size > 0

    tiny = np.full((30, 30, 3), 240, dtype=np.uint8)
    sc_t, _, _, _ = crop_subject_code_single_line(tiny, "format_original")
    gt_t, _, _ = extract_total_crop_m7(tiny, "format_original")
    assert sc_t is not None and gt_t is None


def test_v283_cover_gate_rejects_weak_award_list_grid_and_skew_cutoff():
    norm = PageNormaliser(target_width=1600)

    # Weak partial grid (<420px / quality <0.38) mimicking an award-list table header without valid GT anchor
    award = np.full((2200, 1600, 3), 245, dtype=np.uint8)
    cv2.rectangle(award, (1050, 560), (1410, 625), (30, 30, 30), 2)
    for x in range(1110, 1390, 60):
        cv2.line(award, (x, 560), (x, 625), (30, 30, 30), 2)
    for y in range(680, 1950, 55):
        cv2.line(award, (120, y), (1490, y), (40, 40, 40), 1)
    res_aw = norm.align_page(award, format_id="format_original", enforce_cover_gate=True)
    assert res_aw.is_valid_cover is False
    assert "SHEET_NOT_RECOGNISED" in res_aw.review_reasons

    # 3.7 deg slight tilt must not emit EXCESSIVE_SKEW (cutoff aligned to 4.0 deg), while 4.5 deg does
    mild = _draw_synthetic_comb_sheet(angle_deg=3.7, line_bgr=(25, 25, 25))
    res_mild = norm.align_page(mild, format_id="format_original", enforce_cover_gate=True)
    assert res_mild.is_valid_cover is True
    assert not any("EXCESSIVE_SKEW" in r for r in res_mild.review_reasons)

    heavy = _draw_synthetic_comb_sheet(angle_deg=4.5, line_bgr=(25, 25, 25))
    res_heavy = norm.align_page(heavy, format_id="format_original", enforce_cover_gate=True)
    assert any("EXCESSIVE_SKEW" in r for r in res_heavy.review_reasons)



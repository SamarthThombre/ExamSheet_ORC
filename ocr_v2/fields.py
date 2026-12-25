"""
ocr_v2.fields: Field cropping from aligned canonical cover sheets.
Anchors subject_code ROI relative to detected enrolment comb band with moderate margin.
"""

from dataclasses import dataclass
import sys
from pathlib import Path
from typing import Dict, Any, Optional, Tuple, List
import cv2
import numpy as np

_BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", str(Path(__file__).resolve().parent.parent)))
TEMPLATE_DIR = _BUNDLE_ROOT / "ocr_v2" / "templates"


@dataclass
class FieldCropResult:
    field_name: str
    crop: np.ndarray
    roi_pixels: Tuple[int, int, int, int]           # (x1, y1, x2, y2)
    roi_fraction: Tuple[float, float, float, float]  # (x1, y1, x2, y2)
    alignment_score: float
    status: str                                      # "OK" | "ROI_TO_BE_MEASURED" | "FALLBACK"


def extract_total_crop_tmpl(
    aligned_img: np.ndarray,
    format_id: str,
    tmpl_a: Optional[np.ndarray] = None,
    tmpl_b: Optional[np.ndarray] = None,  # Deprecated unused arg retained for signature compatibility
) -> Tuple[np.ndarray, float, Tuple[int, int, int, int]]:
    """
    Extracts handwritten total marks digit crop using grayscale template matching (Format 1).
    Returns: (crop, match_score, (x1, y1, x2, y2))
    """
    if format_id != "format_original":
        return np.empty((0, 0, 3), dtype=np.uint8), 0.0, (0, 0, 0, 0)

    h, w = aligned_img.shape[:2]
    gray = cv2.cvtColor(aligned_img, cv2.COLOR_BGR2GRAY) if aligned_img.ndim == 3 else aligned_img
    if tmpl_a is None:
        tmpl_path = TEMPLATE_DIR / "tmpl_gt_a.png"
        tmpl_a = cv2.imread(str(tmpl_path), cv2.IMREAD_GRAYSCALE) if tmpl_path.exists() else None
    elif tmpl_a.ndim == 3:
        tmpl_a = cv2.cvtColor(tmpl_a, cv2.COLOR_BGR2GRAY)

    if tmpl_a is None:
        c = aligned_img[int(0.735 * h):int(0.800 * h), int(0.650 * w):min(w, int(0.995 * w))]
        return c, 0.0, (int(0.650 * w), int(0.735 * h), min(w, int(0.995 * w)), int(0.800 * h))
    search_y1, search_y2 = int(0.70 * h), int(0.90 * h)
    search_x1, search_x2 = int(0.35 * w), int(0.85 * w)
    search = gray[search_y1:search_y2, search_x1:search_x2]
    res = cv2.matchTemplate(search, tmpl_a, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, max_loc = cv2.minMaxLoc(res)
    tx, ty = max_loc
    th, tw = tmpl_a.shape[:2]
    abs_x = search_x1 + tx
    abs_y = search_y1 + ty
    cy1, cy2 = max(0, abs_y - 6), min(h, abs_y + th + 12)
    cx1, cx2 = abs_x + tw + 2, min(w, int(0.995 * w))
    crop = aligned_img[cy1:cy2, cx1:cx2]
    return crop, float(max_val), (cx1, cy1, cx2, cy2)


class FieldCropper:
    """Extracts field crops from aligned canonical Format 1 cover sheets."""

    def __init__(self, moderate_margin_h: float = 0.040):
        # Moderate margin around subject code line (~180-220 px height at 1600 canonical width)
        self.moderate_margin_h = moderate_margin_h
        tmpl_a_path = TEMPLATE_DIR / "tmpl_gt_a.png"
        self.tmpl_a = cv2.imread(str(tmpl_a_path), cv2.IMREAD_GRAYSCALE) if tmpl_a_path.exists() else None

    def crop_fields(
        self,
        aligned_img: np.ndarray,
        format_id: str,
        format_config: Dict[str, Any],
        comb_box: Optional[Tuple[Tuple[float, float], Tuple[float, float], float]] = None,
        alignment_score: float = 1.0,
    ) -> Dict[str, FieldCropResult]:
        """
        Crops all configured fields from the aligned page.
        Positions subject_code relative to the detected enrolment comb band.
        """
        h, w = aligned_img.shape[:2]
        fields_config = (format_config or {}).get("fields", {})
        results: Dict[str, FieldCropResult] = {}

        # ---------------------------------------------------------------------
        # 1. ENROLMENT NO CROP
        # ---------------------------------------------------------------------
        if "enrollment_no" in fields_config:
            e_cfg = fields_config["enrollment_no"]
            roi_frac = e_cfg.get("roi", [0.520, 0.260, 0.985, 0.360])

            if comb_box is not None and alignment_score >= 0.30:
                comb_cx, comb_cy = comb_box[0]
                comb_w, comb_h = comb_box[1]
                cell_w = comb_w / 12.0

                # Crop window at least 0.5 comb cell wider than detected comb on each side
                margin_x = max(int(round(0.60 * cell_w)), 30)
                margin_y = max(int(round(0.40 * comb_h)), 25)

                x1 = int(round(comb_cx - comb_w / 2.0 - margin_x))
                x2 = int(round(comb_cx + comb_w / 2.0 + margin_x))
                y1 = int(round(comb_cy - comb_h / 2.0 - margin_y))
                y2 = int(round(comb_cy + comb_h / 2.0 + margin_y))

                pad_left = max(0, -x1)
                pad_top = max(0, -y1)
                pad_right = max(0, x2 - w)
                pad_bottom = max(0, y2 - h)

                valid_x1 = max(0, x1)
                valid_x2 = min(w, x2)
                valid_y1 = max(0, y1)
                valid_y2 = min(h, y2)

                valid_crop = aligned_img[valid_y1:valid_y2, valid_x1:valid_x2]
                if valid_crop.size == 0:
                    crop_e = np.empty((0, 0, 3), dtype=np.uint8)
                    status_e = "CROP_EMPTY"
                else:
                    paper_color = np.median(valid_crop, axis=(0, 1)).astype(np.uint8).tolist()
                    crop_e = cv2.copyMakeBorder(
                        valid_crop,
                        pad_top,
                        pad_bottom,
                        pad_left,
                        pad_right,
                        cv2.BORDER_CONSTANT,
                        value=paper_color,
                    )
                    comb_x1 = comb_cx - comb_w / 2.0
                    comb_x2 = comb_cx + comb_w / 2.0
                    if comb_x1 < 10.0 or comb_x2 > (w - 10.0):
                        status_e = "COMB_TOUCHES_PAGE_EDGE"
                    else:
                        status_e = "OK"
            else:
                x1 = max(0, int(round(roi_frac[0] * w)))
                y1 = max(0, int(round(roi_frac[1] * h)))
                x2 = min(w, int(round(roi_frac[2] * w)))
                y2 = min(h, int(round(roi_frac[3] * h)))
                crop_e = aligned_img[y1:y2, x1:x2].copy()
                status_e = "FALLBACK_NOMINAL_ROI"

            roi_frac_e = (x1 / float(w), y1 / float(h), x2 / float(w), y2 / float(h))

            results["enrollment_no"] = FieldCropResult(
                field_name="enrollment_no",
                crop=crop_e,
                roi_pixels=(x1, y1, x2, y2),
                roi_fraction=tuple(roi_frac_e),
                alignment_score=alignment_score,
                status=status_e,
            )

        # ---------------------------------------------------------------------
        # 2. SUBJECT CODE CROP (Anchored relative to comb band)
        # ---------------------------------------------------------------------
        if "subject_code" in fields_config:
            s_cfg = fields_config["subject_code"]
            base_roi = s_cfg.get("roi", [0.040, 0.280, 0.460, 0.355])

            # Determine vertical center:
            if comb_box is not None and alignment_score >= 0.30:
                comb_cy = comb_box[0][1]
                subj_cy = comb_cy
                status_s = "OK"
            else:
                subj_cy = (base_roi[1] + base_roi[3]) / 2.0 * h
                status_s = "FALLBACK_NOMINAL_ROI"

            # Moderate vertical margin
            half_span = self.moderate_margin_h * h
            sy1 = max(0, int(round(subj_cy - half_span)))
            sy2 = min(h, int(round(subj_cy + half_span)))
            sx1 = max(0, int(round(base_roi[0] * w)))
            sx2 = min(w, int(round(base_roi[2] * w)))

            crop_s = aligned_img[sy1:sy2, sx1:sx2].copy()
            roi_frac_s = (sx1 / float(w), sy1 / float(h), sx2 / float(w), sy2 / float(h))

            results["subject_code"] = FieldCropResult(
                field_name="subject_code",
                crop=crop_s,
                roi_pixels=(sx1, sy1, sx2, sy2),
                roi_fraction=roi_frac_s,
                alignment_score=alignment_score,
                status=status_s,
            )

        # ---------------------------------------------------------------------
        # 3. GRAND TOTAL CROP (Template-matched ROI with wide boundary)
        # ---------------------------------------------------------------------
        if "grand_total" in fields_config:
            gt_cfg = fields_config["grand_total"]
            if gt_cfg.get("status") == "deferred_phase2":
                results["grand_total"] = FieldCropResult(
                    field_name="grand_total",
                    crop=np.empty((0, 0, 3), dtype=np.uint8),
                    roi_pixels=(0, 0, 0, 0),
                    roi_fraction=(0.0, 0.0, 0.0, 0.0),
                    alignment_score=alignment_score,
                    status="ROI_TO_BE_MEASURED",
                )
            else:
                gt_crop, tmpl_score, (gx1, gy1, gx2, gy2) = extract_total_crop_tmpl(
                    aligned_img,
                    format_id,
                    tmpl_a=self.tmpl_a,
                )
                status_gt = "OK" if tmpl_score >= 0.30 else "LOW_TEMPLATE_SCORE"
                results["grand_total"] = FieldCropResult(
                    field_name="grand_total",
                    crop=gt_crop,
                    roi_pixels=(gx1, gy1, gx2, gy2),
                    roi_fraction=(gx1 / float(w), gy1 / float(h), gx2 / float(w), gy2 / float(h)),
                    alignment_score=tmpl_score,
                    status=status_gt,
                )

        # ---------------------------------------------------------------------
        # 4. QUESTION MARKS (Deferred Phase 2)
        # ---------------------------------------------------------------------
        if "question_marks" in fields_config:
            results["question_marks"] = FieldCropResult(
                field_name="question_marks",
                crop=np.empty((0, 0, 3), dtype=np.uint8),
                roi_pixels=(0, 0, 0, 0),
                roi_fraction=(0.0, 0.0, 0.0, 0.0),
                alignment_score=alignment_score,
                status="ROI_TO_BE_MEASURED",
            )

        return results


# -----------------------------------------------------------------------------
# MILESTONE 7 PORTED FIELD CROPPERS (Config-Driven)
# -----------------------------------------------------------------------------

_SUBJ_TEMPLATES: Dict[str, Optional[np.ndarray]] = {}


def _get_subj_template(name: str) -> Optional[np.ndarray]:
    if name not in _SUBJ_TEMPLATES:
        p = TEMPLATE_DIR / f"{name}.png"
        _SUBJ_TEMPLATES[name] = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE) if p.exists() else None
    return _SUBJ_TEMPLATES[name]


def _match_template_rotated(
    roi: np.ndarray,
    tmpl: np.ndarray,
    rotations: Tuple[float, ...] = (0.0, -3.5, 3.5),
    fast_thresh: float = 0.42,
) -> Tuple[float, Tuple[int, int], float]:
    """Tries 0-deg match first and short-circuits at `fast_thresh` before angle sweeps."""
    th, tw = tmpl.shape[:2]
    if roi.shape[0] < th or roi.shape[1] < tw:
        return -1.0, (0, 0), 0.0
    best_val = -1.0
    best_loc = (0, 0)
    best_rot = 0.0
    for rot_t in rotations:
        if rot_t == 0.0:
            rtmpl = tmpl
        else:
            Mt = cv2.getRotationMatrix2D((tw / 2.0, th / 2.0), rot_t, 1.0)
            rtmpl = cv2.warpAffine(tmpl, Mt, (tw, th), borderMode=cv2.BORDER_REPLICATE)
        res = cv2.matchTemplate(roi, rtmpl, cv2.TM_CCOEFF_NORMED)
        _, mv, _, ml = cv2.minMaxLoc(res)
        if mv > best_val:
            best_val = mv
            best_loc = ml
            best_rot = rot_t
        if rot_t == 0.0 and mv >= fast_thresh:
            break
    return float(best_val), best_loc, float(best_rot)


def extract_total_crop_m7(
    c_can: np.ndarray,
    format_id: str,
    tmpl_a: Optional[np.ndarray] = None,
    tmpl_b: Optional[np.ndarray] = None,  # Deprecated unused arg retained for signature compatibility
    cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[np.ndarray], float, Tuple[int, int, int, int]]:
    """
    M7 enhanced Grand Total cropper (config-driven, Format 1 only):
    Matches tmpl_a in [0.70*h..0.90*h, 0.35*w..0.85*w], takes right cell up to page edge.
    """
    h, w = c_can.shape[:2]
    gray = cv2.cvtColor(c_can, cv2.COLOR_BGR2GRAY) if c_can.ndim == 3 else c_can
    m7_cfg = ((cfg or {}).get("fields", {}).get("grand_total", {}).get("m7_rules", {})) if cfg else {}

    if format_id == "format_original":
        if tmpl_a is None:
            tp = TEMPLATE_DIR / "tmpl_gt_a.png"
            tmpl_a = cv2.imread(str(tp), cv2.IMREAD_GRAYSCALE) if tp.exists() else None
        if tmpl_a is not None:
            t_a = cv2.cvtColor(tmpl_a, cv2.COLOR_BGR2GRAY) if tmpl_a.ndim == 3 else tmpl_a
            sw = m7_cfg.get("search_window", [0.70, 0.90, 0.35, 0.85])
            sy1, sy2 = int(h * sw[0]), int(h * sw[1])
            sx1, sx2 = int(w * sw[2]), int(w * sw[3])
            roi = gray[sy1:sy2, sx1:sx2]
            th, tw = t_a.shape[:2]
            best_val, best_loc, best_rot = _match_template_rotated(
                roi, t_a, rotations=(0.0, -2.0, 2.0, -3.5, 3.5), fast_thresh=0.42
            )
            if best_val > float(m7_cfg.get("min_match_score", 0.30)):
                ax = sx1 + best_loc[0]
                ay = sy1 + best_loc[1]
                cx1 = ax + tw + int(m7_cfg.get("x1_offset_px", 2))
                cx2 = min(w, int(0.995 * w))
                cy1 = max(0, ay + int(m7_cfg.get("y1_offset_px", -6)))
                cy2 = min(h, ay + th + int(m7_cfg.get("y2_offset_px", 12)))
                crop = c_can[cy1:cy2, cx1:cx2].copy()
                if abs(best_rot) > 0.5 and crop.size > 0:
                    ch, cw = crop.shape[:2]
                    Mc = cv2.getRotationMatrix2D((cw / 2.0, ch / 2.0), -best_rot, 1.0)
                    crop = cv2.warpAffine(crop, Mc, (cw, ch), borderMode=cv2.BORDER_REPLICATE)
                return crop, float(best_val), (cx1, cy1, cx2, cy2)
            return None, float(best_val), (0, 0, 0, 0)

    return None, 0.0, (0, 0, 0, 0)


def check_total_clipped(crop: np.ndarray, touched_page_edge: bool = False, cfg: Optional[Dict[str, Any]] = None) -> bool:
    """
    Checks if handwritten ink touches the right border of the grand total crop
    (indicating a clipped right-hand side total), while ignoring full-height vertical table border lines.
    """
    if crop is None or crop.size == 0:
        return True
    h, w = crop.shape[:2]
    if w < 15 or h < 15:
        return True

    m7_cfg = ((cfg or {}).get("fields", {}).get("grand_total", {}).get("m7_rules", {})) if cfg else {}
    strip_px = int(m7_cfg.get("clip_border_strip_px", 4))
    v_ratio = float(m7_cfg.get("clip_vertical_line_ratio", 0.65))
    dark_delta = float(m7_cfg.get("clip_dark_delta", 45.0))
    edge_min_px = int(m7_cfg.get("clip_edge_min_pixels", 28))
    inner_min_px = int(m7_cfg.get("clip_inner_min_pixels", 32))

    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    paper_med = float(np.median(gray))
    thresh_val = paper_med - dark_delta

    full_right = gray[:, max(0, w - (strip_px + 1)):w]
    row_dark = np.any(full_right < thresh_val, axis=1)
    if np.sum(row_dark) >= int(v_ratio * h):
        return False

    ry1, ry2 = int(0.25 * h), int(0.75 * h)
    right_strip = gray[ry1:ry2, max(0, w - strip_px):w]
    if right_strip.size == 0:
        return False
    dark_pixels = int(np.sum(right_strip < thresh_val))
    if touched_page_edge and dark_pixels >= edge_min_px:
        return True
    if dark_pixels >= inner_min_px:
        return True
    return False


def crop_subject_code_single_line(
    c_can: np.ndarray,
    format_id: str,
    comb_box: Optional[Any] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[np.ndarray, Tuple[int, int, int, int], Optional[np.ndarray], Optional[Tuple[int, int, int, int]]]:
    """
    Extracts strictly the single handwritten Subject Code line above its underline
    by template-anchoring to the printed 'Subject Code' label on the canonical image.
    Returns (left_crop, left_bbox, right_crop, right_bbox).
    """
    from ocr_v2.cell_reader import apply_crop_remedy
    if format_id != "format_original":
        return None, None, None, None
    h, w = c_can.shape[:2]
    gray = cv2.cvtColor(c_can, cv2.COLOR_BGR2GRAY) if c_can.ndim == 3 else c_can

    tmpl_a = _get_subj_template("tmpl_subj_a")
    comb_cy = float(comb_box[0][1]) if (comb_box is not None and len(comb_box) > 0) else None
    if comb_cy is not None:
        sx1, sy1 = int(0.130 * w), max(0, int(comb_cy - 70))
        sx2, sy2 = int(0.538 * w), min(h, int(comb_cy + 26))
    else:
        sx1, sy1, sx2, sy2 = int(0.130 * w), int(0.280 * h), int(0.538 * w), int(0.350 * h)

    if tmpl_a is not None:
        if comb_cy is not None:
            ry1, ry2 = max(0, int(comb_cy - 115)), min(h, int(comb_cy + 30))
        else:
            ry1, ry2 = int(0.18 * h), int(0.44 * h)
        rx1, rx2 = int(0.02 * w), int(0.22 * w)
        roi = gray[ry1:ry2, rx1:rx2]
        th, tw = tmpl_a.shape[:2]
        best_mv, best_ml, _ = _match_template_rotated(
            roi, tmpl_a, rotations=(0.0, -4.0, 4.0), fast_thresh=0.42
        )
        if best_mv >= 0.35:
            ax, ay = rx1 + best_ml[0], ry1 + best_ml[1]
            sx1 = max(int(0.130 * w), ax + tw - 10)
            sx2 = min(int(0.538 * w), ax + tw + 620)
            sy1 = max(0, ay - 14)
            sy2 = min(h, ay + th + 12)
    crop_a = c_can[sy1:sy2, sx1:sx2].copy()
    crop_a = apply_crop_remedy(crop_a, pad_pct=0.04, remove_border=True)
    return crop_a, (sx1, sy1, sx2, sy2), None, None


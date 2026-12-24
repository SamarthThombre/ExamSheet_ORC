"""
ocr_v2.formats: Color-agnostic Format 1 (format_original) cover-sheet detection.
Uses pure grayscale template matching and structural 12-cell grid geometry
with zero color-mask assumptions so red, black, blue, grayscale, and 180-deg
rotated scans are detected uniformly while non-covers return UNKNOWN.
"""

from dataclasses import dataclass, field
import sys
from pathlib import Path
from typing import Dict, Any, List, Tuple, Optional
import cv2
import numpy as np

_BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", str(Path(__file__).resolve().parent.parent)))
TEMPLATE_DIR = _BUNDLE_ROOT / "ocr_v2" / "templates"


def detect_comb_grid_structure(
    gray_can: np.ndarray,
    search_box: Tuple[float, float, float, float] = (0.20, 0.42, 0.46, 0.99),
) -> Tuple[bool, int, float, float]:
    """
    Pure grayscale morphological detector for the 12-cell enrolment comb grid.
    Verifies both outer box geometry AND internal vertical cell dividers so a
    single horizontal underline never produces a false comb match.

    Returns: (found, v_bars_count, bw, aspect)
    """
    hc, wc = gray_can.shape[:2]
    sy1, sy2 = int(hc * search_box[0]), int(hc * search_box[1])
    sx1, sx2 = int(wc * search_box[2]), int(wc * search_box[3])
    roi = gray_can[sy1:sy2, sx1:sx2]
    if roi.size == 0 or roi.shape[0] < 40 or roi.shape[1] < 200:
        return False, 0, 0.0, 0.0

    th = cv2.adaptiveThreshold(
        roi, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 21, 10
    )
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(30, int(0.05 * roi.shape[1])), 1))
    vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, 18))
    h_map = cv2.morphologyEx(th, cv2.MORPH_OPEN, hk)
    v_map = cv2.morphologyEx(th, cv2.MORPH_OPEN, vk)
    grid = cv2.dilate(h_map | v_map, np.ones((3, 3), np.uint8))

    cnts, _ = cv2.findContours(grid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best_found = False
    best_v = 0
    best_bw = 0.0
    best_asp = 0.0

    for c in cnts:
        rect = cv2.minAreaRect(c)
        bw, bh = max(rect[1]), min(rect[1])
        asp = bw / float(bh) if bh > 0 else 0.0
        if bw > 0.30 * roi.shape[1] and 4.2 <= asp <= 16.0 and 26 <= bh <= 115:
            x, y, ww, hh = cv2.boundingRect(c)
            sub_v = v_map[y:y + hh, x:x + ww]
            vcnts, _ = cv2.findContours(sub_v, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            v_bars = sum(1 for vc in vcnts if cv2.boundingRect(vc)[3] >= 0.40 * hh)
            if v_bars >= 6 and (v_bars > best_v or (v_bars == best_v and bw > best_bw)):
                best_found = True
                best_v = v_bars
                best_bw = float(bw)
                best_asp = float(asp)

    return best_found, best_v, best_bw, best_asp


@dataclass
class FormatIdentificationResult:
    format_id: str                      # "format_original" | "UNKNOWN"
    confidence: float                   # 0.0 to 1.0
    needs_review: bool
    reasons: List[str] = field(default_factory=list)
    features: Dict[str, Any] = field(default_factory=dict)


class FormatDetector:
    """Color-agnostic classifier for Format 1 (format_original) vs UNKNOWN."""

    def __init__(
        self,
        min_confidence_threshold: float = 0.40,
        min_aspect: float = 0.55,
        max_aspect: float = 0.95,
    ):
        self.min_confidence = min_confidence_threshold
        self.min_aspect = min_aspect
        self.max_aspect = max_aspect

        p_gt_a = TEMPLATE_DIR / "tmpl_gt_a.png"
        p_sb_a = TEMPLATE_DIR / "tmpl_subj_a.png"
        assets_dir = _BUNDLE_ROOT / "ocr_v2" / "assets"
        p_crest = assets_dir / "tmpl_crest_a.png"
        p_total_hdr = assets_dir / "tmpl_total_hdr_a.png"

        self.tmpl_gt_a = cv2.imread(str(p_gt_a), cv2.IMREAD_GRAYSCALE) if p_gt_a.exists() else None
        self.tmpl_subj_a = cv2.imread(str(p_sb_a), cv2.IMREAD_GRAYSCALE) if p_sb_a.exists() else None
        self.tmpl_crest_a = cv2.imread(str(p_crest), cv2.IMREAD_GRAYSCALE) if p_crest.exists() else None
        self.tmpl_total_hdr_a = cv2.imread(str(p_total_hdr), cv2.IMREAD_GRAYSCALE) if p_total_hdr.exists() else None

    @staticmethod
    def _match_roi(
        can_gray: np.ndarray,
        tmpl: Optional[np.ndarray],
        y1_r: float,
        y2_r: float,
        x1_r: float,
        x2_r: float,
    ) -> float:
        if tmpl is None:
            return 0.0
        ch, cw = can_gray.shape[:2]
        y1, y2 = int(y1_r * ch), int(y2_r * ch)
        x1, x2 = int(x1_r * cw), int(x2_r * cw)
        roi = can_gray[y1:y2, x1:x2]
        th, tw = tmpl.shape[:2]
        if roi.shape[0] < th or roi.shape[1] < tw:
            return 0.0
        res = cv2.matchTemplate(roi, tmpl, cv2.TM_CCOEFF_NORMED)
        return float(res.max())

    def _score_orientation(self, can_gray: np.ndarray) -> Dict[str, Any]:
        comb_ok, v_bars, comb_bw, comb_asp = detect_comb_grid_structure(can_gray)
        s_gt = self._match_roi(can_gray, self.tmpl_gt_a, 0.65, 0.92, 0.35, 0.85)
        s_sb = self._match_roi(can_gray, self.tmpl_subj_a, 0.18, 0.44, 0.02, 0.32)
        s_crest = self._match_roi(can_gray, self.tmpl_crest_a, 0.02, 0.25, 0.02, 0.70)

        comb_score = 1.0 if (comb_ok and v_bars >= 8) else (0.65 if comb_ok else 0.0)
        if comb_score > 0.0:
            gt_norm = max(0.0, min(1.0, (s_gt - 0.28) / 0.42))
            sb_norm = max(0.0, min(1.0, (s_sb - 0.18) / 0.38))
            cr_norm = max(0.0, min(1.0, (s_crest - 0.14) / 0.30))
            total_score = 0.45 * comb_score + 0.30 * gt_norm + 0.15 * sb_norm + 0.10 * cr_norm
        else:
            total_score = 0.55 * s_gt + 0.25 * s_sb + 0.20 * s_crest

        return {
            "comb_ok": comb_ok,
            "v_bars": v_bars,
            "comb_bw": comb_bw,
            "comb_asp": comb_asp,
            "comb_score": comb_score,
            "s_gt": s_gt,
            "s_sb": s_sb,
            "s_crest": s_crest,
            "total_score": float(total_score),
        }

    def identify(
        self,
        img: np.ndarray,
        can_gray: Optional[np.ndarray] = None,
    ) -> FormatIdentificationResult:
        """
        Determines whether the input is Format 1 (format_original) using pure
        grayscale structural and template features (zero color assumptions).
        Evaluates 180-deg orientation fallback when upright evidence is weak,
        while rejecting blanks, 90-deg sideways scans, and non-cover documents.
        """
        if img is None or img.size == 0:
            return FormatIdentificationResult(
                format_id="UNKNOWN",
                confidence=0.0,
                needs_review=True,
                reasons=["EMPTY_IMAGE"],
                features={},
            )

        h, w = img.shape[:2]

        # 1. Blank / uniform image check
        std_val = float(np.std(img))
        mean_val = float(np.mean(img))
        if std_val < 2.0 or mean_val > 252.0 or mean_val < 20.0:
            return FormatIdentificationResult(
                format_id="UNKNOWN",
                confidence=0.0,
                needs_review=True,
                reasons=["BLANK_OR_UNIFORM_IMAGE"],
                features={"mean": mean_val, "std": std_val},
            )

        # 2. Aspect ratio check (portrait cover sheet bounds; rejects 90-deg rotated sheets)
        ar = w / float(h)
        if ar < self.min_aspect or ar > self.max_aspect:
            return FormatIdentificationResult(
                format_id="UNKNOWN",
                confidence=0.0,
                needs_review=True,
                reasons=[f"INVALID_ASPECT_RATIO_{ar:.3f}"],
                features={"aspect_ratio": ar},
            )

        # 3. Single canonical grayscale image at 1600w
        if can_gray is None:
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
            scale = 1600.0 / float(w)
            target_h = int(round(h * scale))
            can_gray = cv2.resize(gray, (1600, target_h), interpolation=cv2.INTER_AREA)

        # 4. Evaluate upright (0 deg), with conditional 180-deg check if ambiguous
        ev0 = self._score_orientation(can_gray)
        best = ev0
        best_rot = 0

        if not (ev0["comb_ok"] and ev0["v_bars"] >= 8 and ev0["s_gt"] >= 0.38 and ev0["total_score"] >= 0.55):
            ev180 = self._score_orientation(cv2.rotate(can_gray, cv2.ROTATE_180))
            if ev180["total_score"] > ev0["total_score"] + 0.05:
                best = ev180
                best_rot = 180

        comb_ok = best["comb_ok"]
        v_bars = best["v_bars"]
        s_gt = best["s_gt"]
        s_sb = best["s_sb"]
        s_crest = best["s_crest"]
        total_score = best["total_score"]

        # Accept when structural comb + printed Format 1 anchor OR multi-anchor match holds
        anchored_with_comb = comb_ok and (
            s_gt >= 0.32
            or s_sb >= 0.25
            or s_crest >= 0.18
            or (v_bars >= 10 and best["comb_bw"] >= 440.0 and 5.5 <= best["comb_asp"] <= 13.0)
        )
        anchored_no_comb = (s_gt >= 0.48 and (s_sb >= 0.30 or s_crest >= 0.25))
        is_format_1 = (anchored_with_comb or anchored_no_comb) and (total_score >= self.min_confidence or v_bars >= 10)

        conf = float(max(total_score, 0.72 if (comb_ok and v_bars >= 10) else total_score))
        conf = min(1.0, conf)

        features = {
            "mean_intensity": mean_val,
            "aspect_ratio": ar,
            "comb_detected": comb_ok,
            "comb_v_bars": v_bars,
            "anchor_gt_a": s_gt,
            "anchor_subj_a": s_sb,
            "anchor_crest_a": s_crest,
            "best_orientation_deg": best_rot,
            "score_format_original": conf,
        }

        if is_format_1:
            return FormatIdentificationResult(
                format_id="format_original",
                confidence=conf,
                needs_review=False,
                reasons=[],
                features=features,
            )

        return FormatIdentificationResult(
            format_id="UNKNOWN",
            confidence=float(conf),
            needs_review=True,
            reasons=[f"LOW_FORMAT_CONFIDENCE_{conf:.2f}"],
            features=features,
        )

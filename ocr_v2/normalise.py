"""
ocr_v2.normalise: Image decoding, EXIF orientation correction, fast cover pre-gate,
and single-pass color-agnostic enrolment-comb page deskew & alignment (Format 1).
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Union, Optional, Tuple, List, Dict, Any
import io
import sys
import cv2
import numpy as np
from PIL import Image, ImageOps

_BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", str(Path(__file__).resolve().parent.parent)))


@dataclass
class TransformMatrix:
    dx: float = 0.0
    dy: float = 0.0
    rot_deg: float = 0.0
    matrix: Optional[np.ndarray] = None


@dataclass
class AlignmentResult:
    image: np.ndarray
    transform: TransformMatrix
    quality_score: float
    needs_review: bool
    review_reasons: List[str] = field(default_factory=list)
    comb_box: Optional[Tuple[Tuple[float, float], Tuple[float, float], float]] = None
    comb_v_bars: int = 0
    is_valid_cover: bool = True


def _normalize_rect_angle(angle: float) -> float:
    rot_angle = angle if angle < 45 else angle - 180
    if rot_angle > 45:
        rot_angle -= 90
    elif rot_angle < -45:
        rot_angle += 90
    return float(rot_angle)


class PageNormaliser:
    """Normalises input Format 1 sheets to canonical coordinates in a single pass."""

    def __init__(self, target_width: int = 1600):
        self.target_width = target_width
        gt_path = _BUNDLE_ROOT / "ocr_v2" / "templates" / "tmpl_gt_a.png"
        if not gt_path.exists():
            gt_path = _BUNDLE_ROOT / "ocr_v2" / "assets" / "tmpl_gt_a.png"
        self._tmpl_gt_a = cv2.imread(str(gt_path), cv2.IMREAD_GRAYSCALE) if gt_path.exists() else None

    def decode(self, input_data: Union[str, Path, bytes, np.ndarray]) -> np.ndarray:
        """
        Decodes input image with EXIF orientation correction.
        Uses fast reduced-size JPEG decode when input is high-resolution JPEG.
        """
        if isinstance(input_data, np.ndarray):
            img = input_data.copy()
            return self._apply_exif_orientation_array(img)

        if isinstance(input_data, bytes):
            is_jpeg = input_data.startswith(b"\xff\xd8\xff")
            if is_jpeg:
                try:
                    pimg = Image.open(io.BytesIO(input_data))
                    pimg = ImageOps.exif_transpose(pimg)
                    w, h = pimg.size
                    if max(w, h) > 2800:
                        arr = np.frombuffer(input_data, dtype=np.uint8)
                        decoded = cv2.imdecode(arr, cv2.IMREAD_REDUCED_COLOR_2)
                        return decoded
                    return cv2.cvtColor(np.array(pimg), cv2.COLOR_RGB2BGR)
                except Exception:
                    arr = np.frombuffer(input_data, dtype=np.uint8)
                    return cv2.imdecode(arr, cv2.IMREAD_COLOR)
            arr = np.frombuffer(input_data, dtype=np.uint8)
            return cv2.imdecode(arr, cv2.IMREAD_COLOR)

        path = Path(input_data)
        if not path.exists():
            raise FileNotFoundError(f"Image file not found: {path}")

        ext = path.suffix.lower()
        if ext in [".jpg", ".jpeg"]:
            try:
                pimg = Image.open(path)
                pimg = ImageOps.exif_transpose(pimg)
                w, h = pimg.size
                if max(w, h) > 2800:
                    decoded = cv2.imread(str(path), cv2.IMREAD_REDUCED_COLOR_2)
                    if decoded is not None:
                        return decoded
                return cv2.cvtColor(np.array(pimg.convert("RGB")), cv2.COLOR_RGB2BGR)
            except Exception:
                return cv2.imread(str(path), cv2.IMREAD_COLOR)
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError(f"Failed to read image from path: {path}")
        return img

    def _apply_exif_orientation_array(self, img: np.ndarray) -> np.ndarray:
        return img

    def resize_to_canonical_width(self, img: np.ndarray) -> Tuple[np.ndarray, float]:
        """Resizes image to target_width (1600 px), preserving aspect ratio."""
        h, w = img.shape[:2]
        scale = self.target_width / float(w)
        target_h = int(round(h * scale))
        resized = cv2.resize(img, (self.target_width, target_h), interpolation=cv2.INTER_AREA)
        return resized, scale

    def validate_canvas(
        self,
        img: np.ndarray,
        can_gray: Optional[np.ndarray] = None,
        min_aspect: float = 0.55,
        max_aspect: float = 0.95,
    ) -> Tuple[bool, float, List[str], Dict[str, Any]]:
        """
        Lightweight (<1 ms) pre-gate replacing FormatDetector's blank/aspect checks.
        Rejects empty images, uniform blank/dark scans, and landscape/90-deg scans.
        Returns: (is_ok, aspect_ratio, reasons, features)
        """
        if img is None or img.size == 0:
            return False, 0.0, ["EMPTY_IMAGE"], {}

        h, w = img.shape[:2]
        ar = w / float(h) if h > 0 else 0.0
        stats_arr = can_gray if can_gray is not None else img
        mean_val = float(np.mean(stats_arr))
        std_val = float(np.std(stats_arr))

        if std_val < 2.0 or mean_val > 252.0 or mean_val < 20.0:
            return False, ar, ["BLANK_OR_UNIFORM_IMAGE"], {
                "mean_intensity": mean_val,
                "std_intensity": std_val,
                "aspect_ratio": ar,
            }

        if ar < min_aspect or ar > max_aspect:
            return False, ar, [f"INVALID_ASPECT_RATIO_{ar:.3f}"], {
                "mean_intensity": mean_val,
                "std_intensity": std_val,
                "aspect_ratio": ar,
            }

        return True, ar, [], {"mean_intensity": mean_val, "std_intensity": std_val, "aspect_ratio": ar}

    def _match_gt_anchor(self, can_gray: np.ndarray) -> float:
        """Fast normalized cross-correlation against printed GRAND TOTAL label."""
        if self._tmpl_gt_a is None:
            return 0.0
        ch, cw = can_gray.shape[:2]
        roi = can_gray[int(0.64 * ch):int(0.92 * ch), int(0.35 * cw):int(0.85 * cw)]
        th, tw = self._tmpl_gt_a.shape[:2]
        if roi.shape[0] < th or roi.shape[1] < tw:
            return 0.0
        res = cv2.matchTemplate(roi, self._tmpl_gt_a, cv2.TM_CCOEFF_NORMED)
        return float(res.max())

    def _detect_comb_box_detailed(
        self,
        img_can: np.ndarray,
    ) -> Tuple[Optional[Tuple[Tuple[float, float], Tuple[float, float], float]], float, str, int]:
        """
        Pure grayscale structural detector for the 12-cell enrolment comb grid.
        Returns: (best_rect, quality_score, status_str, v_bars)
        """
        hc, wc = img_can.shape[:2]
        sy1, sy2 = int(hc * 0.200), int(hc * 0.410)
        sx1, sx2 = int(wc * 0.460), int(wc * 0.995)

        crop = img_can[sy1:sy2, sx1:sx2]
        if crop.size == 0 or crop.shape[0] < 40 or crop.shape[1] < 200:
            return None, 0.0, "CROP_EMPTY", 0

        gray_crop = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
        thresh = cv2.adaptiveThreshold(
            gray_crop, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 21, 10
        )
        hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(30, int(crop.shape[1] * 0.05)), 1))
        vk = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 14))
        h_map = cv2.morphologyEx(thresh, cv2.MORPH_OPEN, hk)
        v_map = cv2.morphologyEx(thresh, cv2.MORPH_OPEN, vk)
        grid = cv2.dilate(h_map | v_map, np.ones((3, 3), np.uint8))

        contours, _ = cv2.findContours(grid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        thresh_closed = cv2.morphologyEx(thresh, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        raw_cnts, _ = cv2.findContours(thresh_closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        best_rect = None
        best_score = -1.0
        best_aspect = 0.0
        best_area = 0.0
        best_touches = False
        best_bw = 0.0
        best_v_bars = 0

        for cnt in list(contours) + list(raw_cnts):
            bx, by, bw_b, bh_b = cv2.boundingRect(cnt)
            touches_top_bot = (by <= 2) or (by + bh_b >= crop.shape[0] - 2)
            rect = cv2.minAreaRect(cnt)
            (cx, cy), (bw, bh), angle = rect
            if bw < bh:
                bw, bh = bh, bw
                angle += 90
            aspect = bw / float(bh) if bh > 0 else 0.0
            area = bw * bh
            if bw > 0.30 * crop.shape[1] and 4.2 <= aspect <= 16.0 and 26 <= bh <= 115:
                sub_th = thresh[by:by + bh_b, bx:bx + bw_b]
                ink_fill = float(np.mean(sub_th > 0)) if sub_th.size else 1.0
                if ink_fill > 0.45:
                    continue
                sub_v = v_map[by:by + bh_b, bx:bx + bw_b]
                vcnts, _ = cv2.findContours(sub_v, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                v_bars = sum(1 for vc in vcnts if cv2.boundingRect(vc)[3] >= 0.35 * max(1, bh_b))
                asp_score = max(0.0, 1.0 - abs(aspect - 8.5) / 4.0)
                h_score = 1.0 if 48 <= bh <= 98 else 0.6
                # Strongly prefer multi-cell comb grids over empty outer rectangles
                v_score = (2.0 + min(1.5, v_bars / 11.0)) if v_bars >= 5 else 0.35
                touch_penalty = 0.05 if touches_top_bot else 1.0
                score = area * asp_score * h_score * v_score * touch_penalty
                if score > best_score:
                    best_score = score
                    best_aspect = aspect
                    best_area = area
                    best_touches = touches_top_bot
                    best_bw = bw
                    best_v_bars = v_bars
                    best_rect = ((cx + sx1, cy + sy1), (bw, bh), angle)

        if best_rect is None:
            return None, 0.0, "COMB_NOT_FOUND", 0

        status = "OK"
        if best_aspect < 6.5 or best_bw < 420.0 or best_touches or best_score < 5000:
            status = "COMB_NOT_FULLY_DETECTED"

        aspect_score = max(0.0, 1.0 - abs(best_aspect - 8.8) / 5.0)
        area_ratio = best_area / (crop.shape[0] * crop.shape[1])
        area_score = min(1.0, area_ratio / 0.12)
        quality = 0.5 * aspect_score + 0.5 * area_score
        if status == "COMB_NOT_FULLY_DETECTED":
            quality = min(quality, 0.45)

        return best_rect, float(quality), status, best_v_bars

    def detect_comb_box(
        self,
        img_can: np.ndarray,
    ) -> Tuple[Optional[Tuple[Tuple[float, float], Tuple[float, float], float]], float, str]:
        """Public 3-tuple comb box detector for unit & geometry consumers."""
        rect, quality, status, _ = self._detect_comb_box_detailed(img_can)
        return rect, quality, status

    def _resolve_orientation_and_comb(
        self,
        can_gray: np.ndarray,
        upright_comb: Optional[Tuple[Optional[Tuple], float, str, int]] = None,
    ) -> Tuple[bool, Tuple[Optional[Tuple], float, str, int], float]:
        """
        Single-pass orientation check reusing the upright comb detection result.
        Evaluates 180-deg flip ONLY when upright multi-cell comb evidence is absent/weak.
        Returns: (was_flipped, chosen_comb_tuple, s_gt_score)
        """
        comb0 = upright_comb if upright_comb is not None else self._detect_comb_box_detailed(can_gray)
        rect0, q0, st0, v0 = comb0

        # Fast path: upright multi-cell enrolment comb clearly found -> skip 180 check
        if rect0 is not None and v0 >= 6 and q0 >= 0.40:
            return False, comb0, 0.0

        can_180 = cv2.rotate(can_gray, cv2.ROTATE_180)
        comb180 = self._detect_comb_box_detailed(can_180)
        rect180, q180, st180, v180 = comb180

        if rect180 is not None and v180 >= 6:
            if rect0 is None or v0 < 6 or (v180 > v0 + 2 and q180 > q0):
                return True, comb180, 0.0
            return False, comb0, 0.0

        if rect0 is not None and v0 >= 6:
            return False, comb0, 0.0

        s_gt0 = self._match_gt_anchor(can_gray)
        s_gt180 = self._match_gt_anchor(can_180)
        if max(s_gt0, s_gt180) >= 0.45:
            if s_gt180 > s_gt0 + 0.10:
                return True, comb180, s_gt180
            return False, comb0, s_gt0

        # Fallback for synthetic grayscale fixtures with no printed templates or comb
        hc, wc = can_gray.shape[:2]
        top_ink = np.sum(can_gray[: max(1, int(hc * 0.20)), :] < 140)
        bot_ink = np.sum(can_gray[int(hc * 0.80) :, :] < 140)
        if top_ink < (hc * wc * 0.005) and bot_ink > (hc * wc * 0.015):
            return True, comb180, max(s_gt0, s_gt180)

        return False, comb0, s_gt0

    def check_orientation_0_180(
        self,
        img: np.ndarray,
        can_gray: Optional[np.ndarray] = None,
    ) -> Tuple[np.ndarray, bool]:
        """
        Detects if page is inverted (180 degrees) using single-pass comb-grid geometry,
        GT template tiebreak, and dark-ink fallback for template-free synthetic fixtures.
        """
        h, w = img.shape[:2]
        if can_gray is None:
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
            scale = self.target_width / float(w)
            can_gray = cv2.resize(gray, (self.target_width, int(round(h * scale))), interpolation=cv2.INTER_AREA)

        was_flipped, _, _ = self._resolve_orientation_and_comb(can_gray)
        if was_flipped:
            return cv2.rotate(img, cv2.ROTATE_180), True
        return img, False

    def align_page(
        self,
        img: np.ndarray,
        format_id: str = "format_original",
        format_config: Optional[Dict[str, Any]] = None,
        align_mode: str = "comb_center",
        pre_can: Optional[np.ndarray] = None,
        pre_can_gray: Optional[np.ndarray] = None,
        enforce_cover_gate: bool = False,
    ) -> AlignmentResult:
        """
        Normalises and aligns Format 1 page in a single pass.
        Fixes deskew rotation direction (+rot_angle) and stores `oriented_canonical`.
        """
        reasons: List[str] = []

        if pre_can is not None:
            img_can = pre_can
        else:
            img_can, _ = self.resize_to_canonical_width(img)

        can_gray = (
            pre_can_gray
            if pre_can_gray is not None
            else (cv2.cvtColor(img_can, cv2.COLOR_BGR2GRAY) if img_can.ndim == 3 else img_can)
        )

        # Single-pass 0/180 orientation check + comb detection
        was_flipped, (rect, quality, status, v_bars), s_gt_hint = self._resolve_orientation_and_comb(can_gray)
        if was_flipped:
            reasons.append("PAGE_ROTATED_180_CORRECTED")
            img_can = cv2.rotate(img_can, cv2.ROTATE_180)
            can_gray = cv2.rotate(can_gray, cv2.ROTATE_180)

        hc, wc = img_can.shape[:2]

        # Cover gate (used in routers_v2 replacing FormatDetector): reject non-cover docs/noise when comb is absent or implausibly weak without GT anchor
        if enforce_cover_gate and (
            rect is None
            or v_bars < 5
            or status == "COMB_NOT_FULLY_DETECTED"
        ):
            gt_score = s_gt_hint if s_gt_hint > 0.0 else self._match_gt_anchor(can_gray)
            if gt_score < 0.45:
                res = AlignmentResult(
                    image=img_can,
                    transform=TransformMatrix(rot_deg=0.0),
                    quality_score=float(gt_score),
                    needs_review=True,
                    review_reasons=["SHEET_NOT_RECOGNISED"],
                    comb_box=None,
                    comb_v_bars=int(v_bars),
                    is_valid_cover=False,
                )
                res.oriented_canonical = img_can
                return res

        if rect is None:
            reasons.append("RESCAN_RECOMMENDED: COMB_DETECTION_FAILED")
            reasons.append(f"COMB_DETECTION_FAILED_{status}")
            res = AlignmentResult(
                image=img_can,
                transform=TransformMatrix(rot_deg=0.0),
                quality_score=0.0,
                needs_review=True,
                review_reasons=reasons,
                comb_box=None,
                comb_v_bars=0,
                is_valid_cover=True,
            )
            res.oriented_canonical = img_can
            return res

        (cx, cy), (bw, bh), angle = rect
        rot_angle = _normalize_rect_angle(angle)

        needs_review = False

        if status == "COMB_NOT_FULLY_DETECTED":
            needs_review = True
            reasons.append("RESCAN_RECOMMENDED: COMB_NOT_FULLY_DETECTED")

        c_left = cx - bw / 2.0
        c_right = cx + bw / 2.0
        c_top = cy - bh / 2.0
        c_bot = cy + bh / 2.0
        if c_left < 10.0 or c_right > (wc - 10.0) or c_top < 10.0 or c_bot > (hc - 10.0):
            needs_review = True
            reasons.append("RESCAN_RECOMMENDED: COMB_TOUCHES_PAGE_EDGE")

        if abs(rot_angle) > 15.0:
            reasons.append(f"RESCAN_RECOMMENDED: EXCESSIVE_SKEW_{rot_angle:.1f}_DEG")
            res = AlignmentResult(
                image=img_can,
                transform=TransformMatrix(rot_deg=rot_angle),
                quality_score=quality * 0.5,
                needs_review=True,
                review_reasons=reasons,
                comb_box=rect,
                comb_v_bars=int(v_bars),
                is_valid_cover=True,
            )
            res.oriented_canonical = img_can
            return res

        if format_config and "fields" in format_config and "enrollment_no" in format_config["fields"]:
            e_roi = format_config["fields"]["enrollment_no"]["roi"]
            cx_nom = (e_roi[0] + e_roi[2]) / 2.0 * wc
            cy_nom = (e_roi[1] + e_roi[3]) / 2.0 * hc
        else:
            cx_nom = 0.7525 * wc
            cy_nom = 0.3100 * hc

        dx = cx_nom - cx
        dy = cy_nom - cy

        # +rot_angle levels up-to-right edges clockwise in OpenCV getRotationMatrix2D
        if abs(rot_angle) < 0.08 and abs(dx) < 0.5 and abs(dy) < 0.5:
            aligned_img = img_can
            M_rot = np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float64)
        else:
            rot_pivot = (wc / 2.0, hc / 2.0) if align_mode == "image_center" else (cx, cy)
            M_rot = cv2.getRotationMatrix2D(rot_pivot, rot_angle, 1.0)
            M_rot[0, 2] += dx
            M_rot[1, 2] += dy
            aligned_img = cv2.warpAffine(
                img_can,
                M_rot,
                (wc, hc),
                flags=cv2.INTER_CUBIC,
                borderMode=cv2.BORDER_REPLICATE,
            )

        if abs(rot_angle) > 4.0:
            needs_review = True
            reasons.append(f"RESCAN_RECOMMENDED: EXCESSIVE_SKEW_{rot_angle:.1f}_DEG")
        if quality < 0.50:
            needs_review = True
            reasons.append(f"RESCAN_RECOMMENDED: LOW_COMB_QUALITY_{quality:.2f}")

        aligned_comb_box = ((cx_nom, cy_nom), (bw, bh), 0.0)

        res = AlignmentResult(
            image=aligned_img,
            transform=TransformMatrix(dx=dx, dy=dy, rot_deg=rot_angle, matrix=M_rot),
            quality_score=float(quality),
            needs_review=needs_review,
            review_reasons=reasons,
            comb_box=aligned_comb_box,
            comb_v_bars=int(v_bars),
            is_valid_cover=True,
        )
        res.oriented_canonical = img_can
        return res

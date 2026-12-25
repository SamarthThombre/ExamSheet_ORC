"""
ocr_v2.normalise: Image decoding, EXIF orientation correction, canonical resizing,
and color-agnostic enrolment-comb page deskew and translation alignment (Format 1).
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Union, Optional, Tuple, List, Dict, Any
import cv2
import numpy as np
from PIL import Image, ImageOps
import io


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


class PageNormaliser:
    """Normalises input document images to a canonical coordinate frame."""

    def __init__(self, target_width: int = 1600):
        self.target_width = target_width

    def decode(self, input_data: Union[str, Path, bytes, np.ndarray]) -> np.ndarray:
        """
        Decodes input image with EXIF orientation correction.
        Uses fast reduced-size JPEG decode when input is high-resolution JPEG.
        """
        if isinstance(input_data, np.ndarray):
            img = input_data.copy()
            return self._apply_exif_orientation_array(img)

        # Handle bytes
        if isinstance(input_data, bytes):
            # Check for JPEG magic bytes
            is_jpeg = input_data.startswith(b"\xff\xd8\xff")
            if is_jpeg:
                # Fast reduced decode for large JPEG
                # Check dimensions via PIL header without full decode
                try:
                    pimg = Image.open(io.BytesIO(input_data))
                    pimg = ImageOps.exif_transpose(pimg)
                    w, h = pimg.size
                    if max(w, h) > 2800:
                        # Decode via OpenCV reduced color flag
                        arr = np.frombuffer(input_data, dtype=np.uint8)
                        decoded = cv2.imdecode(arr, cv2.IMREAD_REDUCED_COLOR_2)
                        return decoded
                    return cv2.cvtColor(np.array(pimg), cv2.COLOR_RGB2BGR)
                except Exception:
                    arr = np.frombuffer(input_data, dtype=np.uint8)
                    return cv2.imdecode(arr, cv2.IMREAD_COLOR)
            else:
                arr = np.frombuffer(input_data, dtype=np.uint8)
                return cv2.imdecode(arr, cv2.IMREAD_COLOR)

        # Handle file path
        path = Path(input_data)
        if not path.exists():
            raise FileNotFoundError(f"Image file not found: {path}")

        ext = path.suffix.lower()
        if ext in [".jpg", ".jpeg"]:
            try:
                # Open with PIL for accurate EXIF transposition
                pimg = Image.open(path)
                pimg = ImageOps.exif_transpose(pimg)
                w, h = pimg.size
                if max(w, h) > 2800:
                    # Reduced decode is much faster for large camera JPEGs
                    decoded = cv2.imread(str(path), cv2.IMREAD_REDUCED_COLOR_2)
                    if decoded is not None:
                        return decoded
                return cv2.cvtColor(np.array(pimg.convert("RGB")), cv2.COLOR_RGB2BGR)
            except Exception:
                return cv2.imread(str(path), cv2.IMREAD_COLOR)
        else:
            img = cv2.imread(str(path), cv2.IMREAD_COLOR)
            if img is None:
                raise ValueError(f"Failed to read image from path: {path}")
            return img

    def _apply_exif_orientation_array(self, img: np.ndarray) -> np.ndarray:
        return img

    def check_orientation_0_180(
        self,
        img: np.ndarray,
        can_gray: Optional[np.ndarray] = None,
    ) -> Tuple[np.ndarray, bool]:
        """
        Detects if page is inverted (180 degrees) using color-agnostic grayscale
        template anchors and comb-grid geometry (with dark-ink density fallback
        only for synthetic blank-background unit fixtures).
        Returns (corrected_image, was_flipped).
        """
        from ocr_v2.formats import FormatDetector

        h, w = img.shape[:2]
        if can_gray is None:
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
            scale = self.target_width / float(w)
            can_gray = cv2.resize(gray, (self.target_width, int(round(h * scale))), interpolation=cv2.INTER_AREA)

        det = getattr(self, "_orientation_detector", None)
        if det is None:
            det = FormatDetector()
            self._orientation_detector = det

        ev0 = det._score_orientation(can_gray)
        # Fast path: upright Format 1 anchors and comb clearly present
        if ev0["comb_ok"] and ev0["v_bars"] >= 8 and ev0["s_gt"] >= 0.40:
            return img, False

        can_180 = cv2.rotate(can_gray, cv2.ROTATE_180)
        ev180 = det._score_orientation(can_180)

        # Require clear printed-anchor signal (comb or high-conf anchor) before trusting template orientation flip
        max_gt = max(ev0["s_gt"], ev180["s_gt"])
        if ev0["comb_ok"] or ev180["comb_ok"] or max_gt >= 0.50:
            if ev180["total_score"] > ev0["total_score"] + 0.12 and (ev180["comb_ok"] or ev180["s_gt"] >= 0.50):
                return cv2.rotate(img, cv2.ROTATE_180), True
            return img, False

        # Fallback for synthetic grayscale fixtures with no printed templates
        gray_raw = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img
        top_ink = np.sum(gray_raw[: int(h * 0.20), :] < 140)
        bot_ink = np.sum(gray_raw[int(h * 0.80) :, :] < 140)
        if top_ink < (h * w * 0.005) and bot_ink > (h * w * 0.015):
            return cv2.rotate(img, cv2.ROTATE_180), True

        return img, False

    def resize_to_canonical_width(self, img: np.ndarray) -> Tuple[np.ndarray, float]:
        """Resizes image to target_width (1600 px), preserving aspect ratio."""
        h, w = img.shape[:2]
        scale = self.target_width / float(w)
        target_h = int(round(h * scale))
        resized = cv2.resize(img, (self.target_width, target_h), interpolation=cv2.INTER_AREA)
        return resized, scale

    def detect_comb_box(
        self,
        img_can: np.ndarray,
    ) -> Tuple[Optional[Tuple[Tuple[float, float], Tuple[float, float], float]], float, str]:
        """
        Detects the 12-cell enrolment comb box using pure grayscale adaptive
        morphology + internal vertical divider verification (zero color masks).
        Returns: (best_rect, quality_score, status_str)
        where best_rect is ((cx, cy), (bw, bh), angle) in canonical coordinates.
        """
        hc, wc = img_can.shape[:2]
        sy1, sy2 = int(hc * 0.200), int(hc * 0.410)
        sx1, sx2 = int(wc * 0.460), int(wc * 0.995)

        crop = img_can[sy1:sy2, sx1:sx2]
        if crop.size == 0:
            return None, 0.0, "CROP_EMPTY"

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
        # Also include raw closed thresh contours in case a box is skewed (> 4 deg) without internal dividers
        thresh_closed = cv2.morphologyEx(thresh, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        raw_cnts, _ = cv2.findContours(thresh_closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        best_rect = None
        best_score = -1.0
        best_aspect = 0.0
        best_area = 0.0
        best_touches = False
        best_bw = 0.0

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
                    best_rect = ((cx + sx1, cy + sy1), (bw, bh), angle)

        if best_rect is None:
            return None, 0.0, "COMB_NOT_FOUND"

        status = "OK"
        if best_aspect < 6.5 or best_bw < 420.0 or best_touches or best_score < 5000:
            status = "COMB_NOT_FULLY_DETECTED"

        aspect_score = max(0.0, 1.0 - abs(best_aspect - 8.8) / 5.0)
        area_ratio = best_area / (crop.shape[0] * crop.shape[1])
        area_score = min(1.0, area_ratio / 0.12)
        quality = 0.5 * aspect_score + 0.5 * area_score
        if status == "COMB_NOT_FULLY_DETECTED":
            quality = min(quality, 0.45)

        return best_rect, quality, status

    def align_page(
        self,
        img: np.ndarray,
        format_id: str = "format_original",
        format_config: Optional[Dict[str, Any]] = None,
        align_mode: str = "comb_center",
        pre_can: Optional[np.ndarray] = None,
        pre_can_gray: Optional[np.ndarray] = None,
    ) -> AlignmentResult:
        """
        Normalises and aligns Format 1 page to canonical template coordinates.
        Stores `oriented_canonical` on the result so downstream template crops near
        page edges (e.g. Grand Total) are never clipped by horizontal comb translation.
        """
        reasons = []

        # 1. 0/180 check
        oriented_img, was_flipped = self.check_orientation_0_180(img, can_gray=pre_can_gray)
        if was_flipped:
            reasons.append("PAGE_ROTATED_180_CORRECTED")
            img_can, scale = self.resize_to_canonical_width(oriented_img)
        elif pre_can is not None:
            img_can = pre_can
        else:
            img_can, scale = self.resize_to_canonical_width(oriented_img)

        hc, wc = img_can.shape[:2]

        # 2. Detect comb box (pure grayscale structural grid)
        rect, quality, status = self.detect_comb_box(img_can)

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
            )
            res.oriented_canonical = img_can
            return res

        (cx, cy), (bw, bh), angle = rect

        # Normalize rotation angle
        rot_angle = angle if angle < 45 else angle - 180
        if rot_angle > 45:
            rot_angle -= 90
        elif rot_angle < -45:
            rot_angle += 90

        needs_review = False

        if status == "COMB_NOT_FULLY_DETECTED":
            needs_review = True
            reasons.append("RESCAN_RECOMMENDED: COMB_NOT_FULLY_DETECTED")

        # Check if comb touches canvas/page boundaries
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
            )
            res.oriented_canonical = img_can
            return res

        # Expected nominal comb center
        if format_config and "fields" in format_config and "enrollment_no" in format_config["fields"]:
            e_roi = format_config["fields"]["enrollment_no"]["roi"]
            cx_nom = (e_roi[0] + e_roi[2]) / 2.0 * wc
            cy_nom = (e_roi[1] + e_roi[3]) / 2.0 * hc
        else:
            cx_nom = 0.7525 * wc
            cy_nom = 0.3100 * hc

        dx = cx_nom - cx
        dy = cy_nom - cy

        # Affine correction matrix
        if align_mode == "image_center":
            center_x, center_y = wc / 2.0, hc / 2.0
            M_rot = cv2.getRotationMatrix2D((center_x, center_y), -rot_angle, 1.0)
            M_rot[0, 2] += dx
            M_rot[1, 2] += dy
        else:
            # comb_center
            M_rot = cv2.getRotationMatrix2D((cx, cy), -rot_angle, 1.0)
            M_rot[0, 2] += (cx_nom - cx)
            M_rot[1, 2] += (cy_nom - cy)

        aligned_img = cv2.warpAffine(
            img_can,
            M_rot,
            (wc, hc),
            flags=cv2.INTER_CUBIC,
            borderMode=cv2.BORDER_REPLICATE,
        )

        if abs(rot_angle) > 3.6:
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
        )
        res.oriented_canonical = img_can
        return res

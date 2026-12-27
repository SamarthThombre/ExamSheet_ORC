"""
ocr_v2.reader: Batched ONNX recognition-only inference over enrolment comb strip
and subject-code crop using PP-OCRv6_medium_rec_onnx.
Strict validation flags: flags mismatches, never overwrites raw values.
"""

from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional, Tuple
import math
import re
import cv2
import numpy as np

from .cell_reader import SharedCellReader, get_ort_session


DIGIT_LOOKALIKE_MAP = {
    "O": "0", "o": "0", "D": "0", "C": "0", "c": "0", "Q": "0", "a": "0",
    "○": "0", "。": "0", "°": "0", "①": "0",
    "I": "1", "l": "1", "L": "1", "t": "1", "T": "1", "J": "1", "j": "1",
    "⊥": "1", "上": "1", "±": "1", "土": "1", "之": "1", "」": "1",
    "(": "1", ")": "1", "/": "1", "\\": "1", "|": "1",
    "一": "1", "—": "1", "–": "1", "−": "1", "－": "1",
    "Z": "2", "z": "2", "r": "2",
    "S": "5", "s": "5",
    "G": "6", "b": "6",
    "=": "7", "≠": "7", "+": "7", "F": "7",
    "B": "8",
    "g": "9", "q": "9",
}

UPSIDE_DOWN_MAP = {
    "0": "0", "O": "0", "o": "0", "Q": "0", "a": "0",
    "8": "8", "B": "8",
    "1": "1", "I": "1", "l": "1", "T": "1", "(": "1", ")": "1",
    "2": "2", "Z": "2", "G": "2", "R": "2",
    "5": "5", "S": "5", "s": "5",
    "6": "9", "9": "6", "E": "9",
}


def _strip_enrollment_label(raw_text: str) -> str:
    s = str(raw_text)
    s = s.replace("\u4e00", "1").replace("\u2014", "-").replace("\u2013", "-").replace("\u2212", "-")
    s = re.sub(r"(?i)\b(?:SR|S\.?R\.?)\s*(?:NO|N0)?\.?\s*\d*", " ", s)
    s = re.sub(r"(?i)\b\d{5}\b\s*(?:SR|S\.?R\.?)", " ", s)
    s = re.sub(r"(?i)\b(?:M\.?E\.?|M\.?TECH|M\.?PHARMA|M\.?SC|MCA|MBA)\b", " ", s)
    s = re.sub(r"(?i)\b(?:in\s*words|in\s*figures)\b.*", " ", s)
    s = re.sub(r"(?i)\b(?:zero|one|two|three|four|five|six|seven|eight|nine|zeso|zere|zern|eignt|youn|tou|clf|ounc)\b", " ", s)
    s = re.sub(
        r"(?i)\b(?:e|é)?n\s*r\s*(?:o|0)?\s*[li1)t]*\s*m?\s*e?\s*n?\s*t?\s*n\s*(?:o|0)\.?",
        " ",
        s,
    )
    s = re.sub(r"(?i)\b(?:enrlt|énrl|énrt|enrl|enroiment)\s*no\.?", " ", s)
    return s.strip()


def legacy_fix_enrollment_no(text: Any) -> Any:
    if text is None:
        return None
    s_raw = str(text).strip()
    if not s_raw:
        return None
    if re.search(r"\b(?:instructions|examination|btech|pages|sgsits|nomenclature|subject)\b", s_raw, re.IGNORECASE):
        return None
    if not re.search(r"\d", s_raw):
        return None
    val = re.sub(
        r"(?i)enrol+ment\s*no\.?|enrlt\s*no\.?|enroiment\s*no\.?|enrl\s*no\.?|énrt\s*no\.?",
        "",
        s_raw,
    )
    val = re.sub(r"[^A-Za-z0-9]", "", val).upper()
    val = re.sub(r"(?i)no$", "", val)
    if len(val) < 4:
        return None

    m12 = re.search(r"([O0DQ][8B][O0DQ][1ILTIJ])([A-Z0-9]{2})([A-Z0-9]{6})", val)
    if m12:
        branch = m12.group(2).replace("0", "C").replace("4", "A")
        tail6 = "".join(DIGIT_LOOKALIKE_MAP.get(c, c) for c in m12.group(3))
        if branch.isalpha() and tail6.isdigit():
            return f"0801{branch}{tail6}"

    suffix = val[-4:]
    sub_map = {
        "S": "5", "s": "5", "C": "0", "c": "0", "g": "9", "q": "9", "Q": "9",
        "l": "1", "I": "1", "L": "1", "t": "1", "T": "1", "D": "0", "B": "8",
        "o": "0", "O": "0", "a": "0", "J": "1",
    }
    fixed_suffix = "".join([sub_map.get(c, c) for c in suffix])
    if not fixed_suffix.isdigit():
        return None
    return "0801CA25" + fixed_suffix


def _map_digit_char(c: str) -> str:
    return DIGIT_LOOKALIKE_MAP.get(c, DIGIT_LOOKALIKE_MAP.get(c.upper(), c))


def _norm_cohort_year(yr_raw: str) -> Optional[str]:
    """Normalizes 2-digit admission cohort year (e.g. 24, 25, 26) recovering 'L5'/'15' -> '25' for 202x decade."""
    yr = "".join(_map_digit_char(c) for c in yr_raw)
    if not yr.isdigit() or len(yr) != 2:
        return None
    if yr[0] == "1" and yr[1] in {"3", "4", "5", "6", "7", "8", "9"}:
        return "2" + yr[1]
    return yr


def _norm_branch_pair(raw_pair: str) -> Optional[str]:
    p = raw_pair.upper()
    if len(p) != 2:
        return None
    c0, c1 = p[0], p[1]
    if c0 in ("C", "G", "0", "O") and c1 in ("A", "4", "R"):
        return "CA"
    if c0.isalpha() and c1.isalpha():
        return p
    return None


def fix_enrollment_no(text: Any) -> Optional[str]:
    """
    Dynamic Format 1 student enrollment/roll number normalizer.
    Preserves actual batch year & branch (e.g. 0801CA24xxxx, 0801CA25xxxx,
    0801CA26xxxx, 0801CS25xxxx) instead of hardcoding a fixed cohort year.
    """
    if text is None:
        return None
    raw = str(text).strip()
    if not raw:
        return None
    if re.search(r"\b(?:instructions|examination|btech|pages|sgsits|nomenclature|subject)\b", raw, re.IGNORECASE):
        return None
    cleaned = _strip_enrollment_label(raw)
    # Recover OCR bracket/chevron confusions for 'C' in '0801 < A...' and preserve Unicode lookalikes ('⊥'->'1') before strip
    cleaned = re.sub(r"(?<=[0O1Il])\s*<\s*(?=[A-Za-z4])", "C", cleaned)
    cleaned = cleaned.translate(str.maketrans({
        "\u22a5": "1", "\u4e0a": "1", "\u00b1": "1", "\u571f": "1", "\u4e4b": "1", "\u300d": "1",
        "\u25cb": "0", "\u3002": "0", "\u00b0": "0", "\u2460": "0",
    }))
    # Preserve case before DIGIT_LOOKALIKE_MAP so lowercase 'g'/'q' -> '9' is not overwritten by 'G'->'6'
    compact = re.sub(r"[^A-Za-z0-9]", "", cleaned)
    if not compact:
        res = legacy_fix_enrollment_no(text)
        return str(res) if res else None

    # 1. Full 12/13-char structure anywhere in string: 0801 + <2-letter branch> + <yr> + <roll4..5>
    m_full = re.search(
        r"([0ODQ][8B][0ODQ][1ILTIJ])([A-Za-z0-9]{2})([A-Za-z0-9]{6,7})",
        compact,
        flags=re.IGNORECASE,
    )
    if m_full:
        branch = _norm_branch_pair(m_full.group(2))
        rest_str = m_full.group(3)
        yr = _norm_cohort_year(rest_str[:2])
        tail_raw = rest_str[2:]
        tail_digits = "".join(_map_digit_char(c) for c in tail_raw)
        if branch and yr and tail_digits.isdigit():
            if len(tail_digits) == 4:
                return f"0801{branch}{yr}{tail_digits}"
            if len(tail_digits) == 5:
                cand4 = tail_digits[1:]
                if cand4[0] in {"2", "3", "5"} and cand4[1] in {"0", "1"}:
                    cand4 = "1" + cand4[1:]
                elif cand4[0] not in {"0", "1"} and tail_digits[0] in {"0", "1"}:
                    cand4 = tail_digits[:4]
                return f"0801{branch}{yr}{cand4}"

    # 1b. Clipped institute prefix with preserved branch + 6 digits (e.g. '801CA241099' or 'CA241099')
    m_branch6 = re.search(r"(?:^|801|01)([CG0O][A4R]|[A-Za-z]{2})([0-9OILTIZSBGQAgq]{6})$", compact, flags=re.IGNORECASE)
    if m_branch6:
        branch = _norm_branch_pair(m_branch6.group(1))
        yr = _norm_cohort_year(m_branch6.group(2)[:2])
        tail4 = "".join(_map_digit_char(c) for c in m_branch6.group(2)[2:])
        if branch and yr and len(tail4) == 4 and tail4.isdigit():
            return f"0801{branch}{yr}{tail4}"

    # 2. Detect 180-degree inverted OCR reads
    has_forward_anchor = bool(re.search(r"[C\(G0O][A4R]\d{2}", compact, re.IGNORECASE))
    ends_with_reversed_080 = bool(re.search(r"[0OQ][8B][0OQ5]$", compact, re.IGNORECASE))

    if not has_forward_anchor and ends_with_reversed_080 and len(compact) >= 8:
        rev_all = list(reversed(compact.upper()))
        mapped_rev = "".join(UPSIDE_DOWN_MAP.get(c, _map_digit_char(c)) for c in rev_all)
        m_rev_full = re.search(r"0801[A-Z]{2}\d{6}", mapped_rev)
        if m_rev_full:
            return m_rev_full.group(0)
        rev_serial_chars = list(reversed(compact[:4].upper()))
        serial_digits = "".join(
            UPSIDE_DOWN_MAP.get(c, _map_digit_char(c)) for c in rev_serial_chars
        )
        if len(serial_digits) == 4 and serial_digits.isdigit():
            return "0801CA25" + serial_digits

    # 3. Extract year+4-digit suffix following explicit CA+YY anchor (e.g. CA24 / CA25 / CA26)
    anchor_yr = re.search(
        r"([CG0O][A4R])([0-9OILTIZSB]{2})(.+)$",
        compact,
        flags=re.IGNORECASE,
    )
    if anchor_yr:
        yr_digits = "".join(_map_digit_char(c) for c in anchor_yr.group(2))
        tail_raw = anchor_yr.group(3).strip()
        tail_digits = "".join(_map_digit_char(c) for c in tail_raw if c.isdigit() or c in DIGIT_LOOKALIKE_MAP or c.upper() in DIGIT_LOOKALIKE_MAP)
        if yr_digits.isdigit() and len(tail_digits) >= 4:
            cand4 = tail_digits[:4]
            if cand4[0] in {"2", "3", "5"} and cand4[1] in {"0", "1"}:
                cand4 = "1" + cand4[1:]
            return f"0801CA{yr_digits}{cand4}"

    # 4. Reversed multi-line read: '1019 0801CA25' or '1099 0801CA24'
    rev_anchor = re.search(r"(\d{4})0?801([CG0O][A4R])(\d{2})?", compact, flags=re.IGNORECASE)
    if rev_anchor:
        yr = rev_anchor.group(3) or "25"
        return f"0801CA{yr}{rev_anchor.group(1)}"

    res = legacy_fix_enrollment_no(text)
    return str(res) if res else None


def extract_comb_box_deskewed(crop: np.ndarray) -> Tuple[Optional[np.ndarray], Optional[np.ndarray], str]:
    """
    Detects and deskews the 12-cell enrolment comb box using pure grayscale
    adaptive morphology and vertical cell-divider verification (color-agnostic).
    Returns: (aligned_comb_image, overlay_image, status_str)
    """
    if crop is None or crop.size == 0:
        return None, None, "COMB_NOT_FOUND"
    h, w = crop.shape[:2]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop

    thresh = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 21, 6
    )
    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(25, int(w * 0.06)), 1))
    v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, max(14, int(h * 0.12))))
    h_lines = cv2.morphologyEx(thresh, cv2.MORPH_OPEN, h_kernel)
    h_lines = cv2.morphologyEx(h_lines, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (25, 3)))
    v_lines = cv2.morphologyEx(thresh, cv2.MORPH_OPEN, v_kernel)
    grid = cv2.dilate(h_lines | v_lines, np.ones((3, 3), np.uint8))

    contours, _ = cv2.findContours(grid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best_rect = None
    best_score = -1.0

    for cnt in contours:
        bx, by, bw_b, bh_b = cv2.boundingRect(cnt)
        rect = cv2.minAreaRect(cnt)
        (cx, cy), (bw, bh), angle = rect
        if bw < bh:
            bw, bh = bh, bw
            angle += 90
        aspect = bw / float(bh) if bh > 0 else 0.0
        area = bw * bh
        min_w_frac = 0.60 * w if w >= 550 else 0.45 * w
        if bw > min_w_frac and 5.0 <= aspect <= 15.5 and max(24.0, 0.08 * h) < bh < 0.72 * h:
            sub_v = v_lines[by:by + bh_b, bx:bx + bw_b]
            vcnts, _ = cv2.findContours(sub_v, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            v_bars = sum(1 for vc in vcnts if cv2.boundingRect(vc)[3] >= 0.35 * max(1, bh_b))
            score = area * (bw / float(w)) * min(1.5, max(0.3, v_bars / 11.0))
            if v_bars >= 4 and score > best_score:
                best_score = score
                best_rect = ((cx, cy), (bw, bh), angle)

    if best_rect is None:
        return None, None, "COMB_NOT_FOUND"

    (cx, cy), (bw, bh), angle = best_rect
    rot_angle = angle if angle < 45 else angle - 180
    if rot_angle > 45:
        rot_angle -= 90
    elif rot_angle < -45:
        rot_angle += 90

    if abs(rot_angle) > 15.0:
        return None, None, f"EXCESSIVE_SKEW_{rot_angle:.1f}"

    M = cv2.getRotationMatrix2D((cx, cy), rot_angle, 1.0)
    rotated = cv2.warpAffine(crop, M, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)

    # Small vertical breathing room preserves tall handwritten strokes (e.g. '4'/'2')
    x1 = max(0, int(round(cx - bw / 2.0)) - 4)
    y1 = max(0, int(round(cy - bh / 2.0)) - 4)
    x2 = min(w, int(round(cx + bw / 2.0)) + 4)
    y2 = min(h, int(round(cy + bh / 2.0)) + 4)

    comb = rotated[y1:y2, x1:x2]
    if comb.shape[0] < 20 or comb.shape[1] < 200:
        return None, None, "DEGENERATE_BOX"

    # Guard against partial comb box crop inside an already centered full-width comb ROI
    if w >= 560 and comb.shape[1] < int(0.75 * w):
        fx1 = max(0, min(x1, 20))
        fx2 = min(w, max(x2, w - 20))
        comb = rotated[y1:y2, fx1:fx2]

    overlay = rotated.copy()
    cv2.rectangle(overlay, (x1, y1), (x2, y2), (0, 0, 255), 2)
    return comb, overlay, "OK"


@dataclass
class FieldRecognitionResult:
    field_name: str
    raw_text: str
    parsed_value: Optional[str]
    confidence: float
    validation_flags: Dict[str, bool] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)
    needs_review: bool = False
    review_reasons: List[str] = field(default_factory=list)


@dataclass
class PageRecognitionResult:
    fields: Dict[str, FieldRecognitionResult]
    needs_review: bool
    review_reasons: List[str] = field(default_factory=list)


def levenshtein_distance(s1: str, s2: str) -> int:
    """Computes Levenshtein edit distance between two strings."""
    if len(s1) > len(s2):
        s1, s2 = s2, s1
    distances = range(len(s1) + 1)
    for i2, c2 in enumerate(s2):
        distances_ = [i2 + 1]
        for i1, c1 in enumerate(s1):
            if c1 == c2:
                distances_.append(distances[i1])
            else:
                distances_.append(1 + min((distances[i1], distances[i1 + 1], distances_[-1])))
        distances = distances_
    return distances[-1]


class BatchedONNXReader:
    """Executes single batched ONNX forward pass for enrolment strip and subject code."""

    def __init__(self, model_name: str = "PP-OCRv6_medium_rec", model_path: Optional[str] = None):
        self.cell_reader = SharedCellReader()
        self.session = get_ort_session(model_path=model_path)
        self.input_name = self.session.get_inputs()[0].name
        # Backward compatibility proxy so self.model.predict(...) works identically
        self.model = self

    def predict(self, crops: List[np.ndarray]) -> List[Dict[str, Any]]:
        """Inference parity helper replacing paddlex model.predict."""
        if not crops:
            return []
        x = self.cell_reader.preprocess_crops(crops)
        ort_outs = self.session.run(None, {self.input_name: x})
        preds = self.cell_reader.decode_predictions(ort_outs[0])
        return [{"rec_text": text, "rec_score": score} for text, score in preds]

    @staticmethod
    def _is_red_dominant_strip(strip: np.ndarray) -> bool:
        """Checks strictly AFTER localization if printed box walls are saturated red ink."""
        if strip.ndim != 3 or strip.shape[2] < 3 or strip.size == 0:
            return False
        border = np.vstack([strip[:3, :], strip[-3:, :]]) if strip.shape[0] > 6 else strip
        r = border[:, :, 2].astype(np.float32)
        g = border[:, :, 1].astype(np.float32)
        b = border[:, :, 0].astype(np.float32)
        red_mask = (r > 100) & ((r - np.maximum(g, b)) > 32)
        return float(np.mean(red_mask)) > 0.08

    def prepare_enrolment_strip(self, crop: np.ndarray, is_format_b: bool = False) -> Tuple[Optional[np.ndarray], float]:
        """
        Extracts deskewed 12-cell comb box using grayscale geometry first;
        applies red-channel dropout ONLY when the isolated comb border is
        actually red ink, otherwise preserves grayscale stroke contrast.
        Returns: (strip_bgr, quality_score)
        """
        if crop is None or crop.size == 0:
            return None, 0.0
        if crop.ndim == 2:
            crop = cv2.cvtColor(crop, cv2.COLOR_GRAY2BGR)

        comb, _, _ = extract_comb_box_deskewed(crop)
        if comb is None:
            if self._is_red_dominant_strip(crop):
                return cv2.cvtColor(crop[:, :, 2], cv2.COLOR_GRAY2BGR), 0.50
            return cv2.cvtColor(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR), 0.50

        if self._is_red_dominant_strip(comb):
            return cv2.cvtColor(comb[:, :, 2], cv2.COLOR_GRAY2BGR), 1.0
        gray_comb = cv2.cvtColor(comb, cv2.COLOR_BGR2GRAY) if comb.ndim == 3 else comb
        return cv2.cvtColor(gray_comb, cv2.COLOR_GRAY2BGR), 1.0

    def prepare_subject_strip(self, crop: np.ndarray) -> np.ndarray:
        """Applies red-channel dropout only for red-printed lines; preserves grayscale contrast otherwise."""
        if crop is None or crop.size == 0:
            return np.zeros((48, 160, 3), dtype=np.uint8)
        if crop.ndim == 2:
            return cv2.cvtColor(crop, cv2.COLOR_GRAY2BGR)
        if self._is_red_dominant_strip(crop):
            return cv2.cvtColor(crop[:, :, 2], cv2.COLOR_GRAY2BGR)
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)

    def _decode_enrolment_pred(
        self,
        pred: Dict[str, Any],
        fields_cfg: Dict[str, Any],
        enrol_crop_status: str = "OK",
    ) -> Tuple[FieldRecognitionResult, List[str]]:
        raw_e = str(pred.get("rec_text", ""))
        score_e = float(pred.get("rec_score", 0.0))

        cleaned_e = fix_enrollment_no(raw_e) or ""

        e_cfg = fields_cfg.get("enrollment_no", {})
        exp_prefix = str(e_cfg.get("expected_prefix", "") or "")
        roll_range = e_cfg.get("roll_range", None)
        pattern = e_cfg.get("pattern", None)

        if re.fullmatch(r"0801[A-Z]{2}\d{6}", cleaned_e):
            tail = cleaned_e[-4:]
            tail_valid = True
            if len(exp_prefix) == 8 and exp_prefix[:6] == cleaned_e[:6] and exp_prefix != cleaned_e[:8] and not re.match(r"0801[A-Z]{2}(24|25|26|27|28)", cleaned_e):
                enforced = exp_prefix + tail
            else:
                enforced = cleaned_e
        else:
            tail = cleaned_e[-4:] if len(cleaned_e) >= 4 else ""
            tail_valid = len(tail) == 4 and tail.isdigit()
            enforced = (exp_prefix + tail) if (tail_valid and len(exp_prefix) == 8) else cleaned_e

        prefix_valid = enforced.startswith(exp_prefix) if exp_prefix else True
        expected_len = (len(exp_prefix) + 4) if len(exp_prefix) == 8 else 12
        length_valid = (len(enforced) == expected_len)
        pattern_valid = bool(re.match(pattern, enforced)) if pattern else True

        tail_num = int(tail) if tail_valid else None
        if roll_range is not None and tail_num is not None:
            roll_range_valid = (roll_range[0] <= tail_num <= roll_range[1])
        else:
            roll_range_valid = True

        e_flags = {
            "prefix_valid": prefix_valid,
            "length_valid": length_valid,
            "pattern_valid": pattern_valid,
            "roll_range_valid": roll_range_valid,
        }

        e_reasons = []
        if enrol_crop_status != "OK":
            e_reasons.append(f"CROP_STATUS_{enrol_crop_status}")
            if enrol_crop_status in ["FALLBACK_NOMINAL_ROI", "COMB_NOT_FULLY_DETECTED", "COMB_TOUCHES_PAGE_EDGE", "CROP_EMPTY"]:
                e_reasons.append(f"RESCAN_RECOMMENDED: {enrol_crop_status}")

        if not prefix_valid:
            e_reasons.append("INVALID_PREFIX")
        if not length_valid:
            e_reasons.append("INVALID_LENGTH")
        if not roll_range_valid:
            e_reasons.append("ROLL_OUT_OF_RANGE")
        if score_e < 0.85:
            e_reasons.append(f"LOW_CONFIDENCE_{score_e:.2f}")

        needs_review_e = len(e_reasons) > 0
        res = FieldRecognitionResult(
            field_name="enrollment_no",
            raw_text=raw_e,
            parsed_value=enforced if (length_valid and pattern_valid) else cleaned_e,
            confidence=score_e,
            validation_flags=e_flags,
            metadata={"tail_4": tail, "enforced_value": enforced},
            needs_review=needs_review_e,
            review_reasons=e_reasons,
        )
        return res, ([f"ENROL_{r}" for r in e_reasons] if needs_review_e else [])

    def _decode_subject_pred(
        self,
        pred: Dict[str, Any],
        fields_cfg: Dict[str, Any],
    ) -> Tuple[FieldRecognitionResult, List[str]]:
        raw_s = str(pred.get("rec_text", ""))
        score_s = float(pred.get("rec_score", 0.0))

        s_cfg = fields_cfg.get("subject_code", {})
        known_codes = s_cfg.get("known_codes", [])
        s_pattern = s_cfg.get("pattern", r"^[A-Z]{2}\d{5}$")

        cand = re.sub(r"(?i)subject\s*code|subject|code", "", raw_s)
        cand = re.sub(r"[^A-Za-z0-9]", "", cand).upper()
        norm = cand.replace("O", "0").replace("I", "1").replace("S", "5").replace("Z", "2")
        m_code = re.search(r"[A-Z]{2}\d{5}", norm)
        extracted = m_code.group(0) if m_code else cand

        best_code = None
        min_d = 999
        if known_codes:
            for probe in [extracted, norm, cand]:
                for kc in known_codes:
                    d = levenshtein_distance(probe, kc)
                    if d < min_d:
                        min_d = d
                        best_code = kc

        matched_code = best_code if min_d <= 2 else None
        pattern_valid = bool(re.match(s_pattern, extracted)) if s_pattern else True
        known_match = (matched_code is not None)

        s_flags = {
            "pattern_valid": pattern_valid,
            "known_match": known_match,
            "exact_match": (extracted == matched_code) if matched_code else False,
        }

        s_reasons = []
        if known_codes and min_d > 2:
            s_reasons.append("NO_KNOWN_CODE_MATCH")
        elif not known_codes and not pattern_valid:
            s_reasons.append("INVALID_SUBJECT_PATTERN")
        if score_s < 0.60:
            s_reasons.append(f"LOW_CONFIDENCE_{score_s:.2f}")

        needs_review_s = len(s_reasons) > 0
        res = FieldRecognitionResult(
            field_name="subject_code",
            raw_text=raw_s,
            parsed_value=extracted if pattern_valid else None,
            confidence=score_s,
            validation_flags=s_flags,
            metadata={"matched_code": matched_code, "edit_distance": min_d, "candidate": cand},
            needs_review=needs_review_s,
            review_reasons=s_reasons,
        )
        return res, ([f"SUBJ_{r}" for r in s_reasons] if needs_review_s else [])

    def read_fields(
        self,
        enrol_crop: Optional[np.ndarray],
        subj_crop: Optional[np.ndarray],
        format_id: str,
        format_config: Dict[str, Any],
        enrol_crop_status: str = "OK",
        subj_crop_status: str = "OK",
    ) -> PageRecognitionResult:
        """
        Executes batched ONNX recognition over enrolment comb strip and optional subject crop.
        """
        fields_cfg = format_config.get("fields", {})
        strip_e, _ = self.prepare_enrolment_strip(enrol_crop) if enrol_crop is not None else (None, 0.0)
        strip_s = self.prepare_subject_strip(subj_crop) if subj_crop is not None else None

        batch_inputs = []
        indices = {}
        if strip_e is not None:
            indices["enrollment_no"] = len(batch_inputs)
            batch_inputs.append(strip_e)
        if strip_s is not None:
            indices["subject_code"] = len(batch_inputs)
            batch_inputs.append(strip_s)

        predictions = list(self.model.predict(batch_inputs)) if batch_inputs else []
        field_results: Dict[str, FieldRecognitionResult] = {}
        page_reasons: List[str] = []

        if "enrollment_no" in indices:
            e_res, e_pr = self._decode_enrolment_pred(predictions[indices["enrollment_no"]], fields_cfg, enrol_crop_status)
            field_results["enrollment_no"] = e_res
            page_reasons.extend(e_pr)

        if "subject_code" in indices:
            s_res, s_pr = self._decode_subject_pred(predictions[indices["subject_code"]], fields_cfg)
            field_results["subject_code"] = s_res
            page_reasons.extend(s_pr)

        return PageRecognitionResult(
            fields=field_results,
            needs_review=len(page_reasons) > 0,
            review_reasons=page_reasons,
        )

    def read_total_marks(self, total_crop: Optional[np.ndarray]) -> Dict[str, Any]:
        """Runs PP-OCR on total marks crop and parses with arithmetic rounding rules."""
        if total_crop is None or total_crop.size == 0:
            return {
                "value": None,
                "raw_text": "",
                "confidence": 0.0,
                "flags": ["EMPTY_CROP", "needs_review"],
            }
        preds = list(self.model.predict([total_crop]))
        if not preds:
            return {
                "value": None,
                "raw_text": "",
                "confidence": 0.0,
                "flags": ["PREDICT_EMPTY", "needs_review"],
            }
        raw_text = str(preds[0].get("rec_text", ""))
        conf = float(preds[0].get("rec_score", 0.0))
        val, flags = parse_total_marks(raw_text, conf)
        return {
            "value": val,
            "raw_text": raw_text,
            "confidence": round(conf, 4),
            "flags": flags,
        }

    def _decode_total_m7_preds(
        self,
        preds: List[Dict[str, Any]],
        has_sub: bool,
        is_clipped: bool = False,
        max_total: float = 70.0,
    ) -> Dict[str, Any]:
        if not preds:
            return {
                "value": None,
                "suggestion": None,
                "raw_text": "",
                "confidence": 0.0,
                "flags": ["ANCHOR_NOT_FOUND", "needs_review"],
                "rescan_recommended": True,
            }
        raw_text = str(preds[0].get("rec_text", "")).strip()
        conf = float(preds[0].get("rec_score", 0.0))
        res = parse_grand_total_m7(raw_text, conf, is_clipped=is_clipped, max_total=max_total)

        res_diff_rec = "LHS_RHS_DIFF_RECOVERED" in res.get("flags", [])
        if has_sub and len(preds) > 1 and (res["value"] is None or res["value"] < 10 or res_diff_rec):
            sub_txt = str(preds[1].get("rec_text", "")).strip()
            sub_conf = float(preds[1].get("rec_score", 0.0))
            sub_res = parse_grand_total_m7(sub_txt, sub_conf, is_clipped=False, max_total=max_total)
            sub_diff_rec = "LHS_RHS_DIFF_RECOVERED" in sub_res.get("flags", [])
            if sub_res["value"] is not None and sub_res["value"] >= 10:
                if (res["value"] is None or res["value"] < 10) or not sub_diff_rec:
                    res = sub_res
        return res

    def _decode_subject_m7_preds(
        self,
        preds: List[Dict[str, Any]],
        declared_code: Optional[str] = None,
        cfg: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        raw_l1, conf_l1 = str(preds[0].get("rec_text", "")).strip(), float(preds[0].get("rec_score", 0.0))
        c_l1, v_l1 = parse_subject_code_shape_grammar(raw_l1, cfg=cfg)
        if len(preds) >= 2:
            raw_l2, conf_l2 = str(preds[1].get("rec_text", "")).strip(), float(preds[1].get("rec_score", 0.0))
            c_l2, v_l2 = parse_subject_code_shape_grammar(raw_l2, cfg=cfg)
            # If dual slash-separated code clipped the first token in raw_l1 while raw_l2 recovered it cleanly, prefer c_l2
            first_tok1 = raw_l1.split("/", 1)[0] if "/" in raw_l1 else ""
            first_tok2 = raw_l2.split("/", 1)[0] if "/" in raw_l2 else ""
            _, v_first1 = parse_subject_code_shape_grammar(first_tok1, cfg=cfg) if first_tok1 else (None, True)
            _, v_first2 = parse_subject_code_shape_grammar(first_tok2, cfg=cfg) if first_tok2 else (None, False)
            if v_l2 and conf_l2 >= 0.80 and "/" in raw_l1 and "/" in raw_l2 and not v_first1 and v_first2:
                chosen_code, shape_valid, chosen_conf, raw_l = c_l2, v_l2, conf_l2, raw_l2
            elif v_l1 and (not v_l2 or conf_l1 >= 0.70 or conf_l1 >= conf_l2):
                chosen_code, shape_valid, chosen_conf, raw_l = c_l1, v_l1, conf_l1, raw_l1
            elif v_l2:
                chosen_code, shape_valid, chosen_conf, raw_l = c_l2, v_l2, conf_l2, raw_l2
            else:
                chosen_code, shape_valid, chosen_conf, raw_l = c_l1, False, conf_l1, raw_l1
        else:
            chosen_code, shape_valid, chosen_conf, raw_l = (c_l1 if v_l1 else None), v_l1, conf_l1, raw_l1

        flags = []
        enable_disagrees = False
        if cfg:
            sc_cfg = cfg.get("fields", {}).get("subject_code", {}) or cfg.get("m7_single_line_crop", {})
            enable_disagrees = bool(
                sc_cfg.get("enable_subject_code_disagrees", False)
                or cfg.get("enable_subject_code_disagrees", False)
            )
        if enable_disagrees and declared_code and shape_valid and chosen_code != declared_code:
            diff_c = sum(1 for a, b in zip(chosen_code or "", declared_code) if a != b)
            if chosen_conf >= 0.96 and diff_c >= 3:
                flags.append("SUBJECT_CODE_DISAGREES")

        if not shape_valid:
            if "INVALID_SHAPE" not in flags:
                flags.append("INVALID_SHAPE")
            if "needs_review" not in flags:
                flags.append("needs_review")
            final_val = declared_code if declared_code else None
        else:
            final_val = declared_code if declared_code else chosen_code

        return {
            "declared_code": declared_code,
            "value": final_val,
            "advisory_read": chosen_code,
            "raw_text": raw_l,
            "confidence": round(float(chosen_conf), 4),
            "shape_valid": shape_valid,
            "copy2_read": None,
            "two_copy_agreement": False,
            "flags": flags,
        }

    def read_total_marks_m7(
        self,
        total_crop: Optional[np.ndarray],
        is_clipped: bool = False,
        is_format_b: bool = False,  # Deprecated unused arg retained for signature compatibility
        max_total: float = 70.0,
        cfg: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Runs PP-OCR on M7 Grand Total crop (with right-shifted fallback for Format 1) and parses with M7 equation grammar."""
        if total_crop is None or total_crop.size == 0:
            return self._decode_total_m7_preds([], False, is_clipped=is_clipped, max_total=max_total)

        m7_cfg = ((cfg or {}).get("fields", {}).get("grand_total", {}).get("m7_rules", {})) if cfg else {}
        subcrop_x = int(m7_cfg.get("fallback_subcrop_x_offset_px", 82))
        batch = [total_crop]
        has_sub = (not is_clipped) and (total_crop.shape[1] > (subcrop_x + 73))
        if has_sub:
            batch.append(total_crop[:, subcrop_x:])

        preds = list(self.model.predict(batch))
        return self._decode_total_m7_preds(preds, has_sub, is_clipped=is_clipped, max_total=max_total)

    def read_subject_code_m7(
        self,
        left_crop: np.ndarray,
        right_crop: Optional[np.ndarray] = None,
        declared_code: Optional[str] = None,
        is_format_b: bool = False,
        cfg: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Reads Format 1 single-line subject code crop using raw + stripped variants,
        validates against shape grammar ([A-Z]{2} + 5 digits), and never overwrites declared_code.
        """
        inputs = [left_crop, self.prepare_subject_strip(left_crop)]
        preds = list(self.model.predict(inputs))
        return self._decode_subject_m7_preds(preds, declared_code=declared_code, cfg=cfg)

    def read_header_batch(
        self,
        enrol_crop: Optional[np.ndarray],
        format_config: Dict[str, Any],
        enrol_crop_status: str = "OK",
        subj_crop: Optional[np.ndarray] = None,
        subj_m7_crop: Optional[np.ndarray] = None,
        gt_crop: Optional[np.ndarray] = None,
        gt_clipped: bool = False,
        extract_total_marks: bool = True,
        use_m7: bool = True,
        declared_code: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Consolidates all Format 1 header field crops (enrolment, subject_code,
        grand_total) into ONE batched ONNX forward pass.
        """
        fields_cfg = (format_config or {}).get("fields", {})
        batch_inputs: List[np.ndarray] = []

        idx_enrol = None
        if enrol_crop is not None:
            strip_e, _ = self.prepare_enrolment_strip(enrol_crop)
            if strip_e is not None:
                idx_enrol = len(batch_inputs)
                batch_inputs.append(strip_e)

        idx_subj_m7 = None
        idx_subj_legacy = None
        if use_m7 and subj_m7_crop is not None and subj_m7_crop.size > 0:
            idx_subj_m7 = len(batch_inputs)
            batch_inputs.append(subj_m7_crop)
        elif subj_crop is not None and subj_crop.size > 0:
            idx_subj_legacy = len(batch_inputs)
            batch_inputs.append(self.prepare_subject_strip(subj_crop))

        idx_gt = None
        m7_gt_cfg = fields_cfg.get("grand_total", {}).get("m7_rules", {}) if use_m7 else {}
        subcrop_x = int(m7_gt_cfg.get("fallback_subcrop_x_offset_px", 82))
        has_gt_sub = False
        if extract_total_marks and gt_crop is not None and gt_crop.size > 0:
            idx_gt = len(batch_inputs)
            batch_inputs.append(gt_crop)
            if use_m7:
                has_gt_sub = (not gt_clipped) and (gt_crop.shape[1] > (subcrop_x + 73))

        preds = list(self.model.predict(batch_inputs)) if batch_inputs else []

        # Queue lazy fallback crops only when Pass-1 reads fail or need recovery
        lazy_inputs: List[np.ndarray] = []
        lazy_subj_idx = None
        if idx_subj_m7 is not None:
            raw_s1 = str(preds[idx_subj_m7].get("rec_text", "")).strip()
            _, v_s1 = parse_subject_code_shape_grammar(raw_s1, cfg=format_config)
            first_tok1 = raw_s1.split("/", 1)[0] if "/" in raw_s1 else ""
            _, v_first1 = (
                parse_subject_code_shape_grammar(first_tok1, cfg=format_config)
                if first_tok1
                else (None, True)
            )
            if (not v_s1) or ("/" in raw_s1 and not v_first1):
                lazy_subj_idx = len(lazy_inputs)
                lazy_inputs.append(self.prepare_subject_strip(subj_m7_crop))

        lazy_gt_idx = None
        tm_res_p1 = None
        if extract_total_marks and idx_gt is not None and use_m7:
            tm_res_p1 = self._decode_total_m7_preds([preds[idx_gt]], False, is_clipped=gt_clipped)
            if has_gt_sub and (
                tm_res_p1["value"] is None
                or tm_res_p1["value"] < 10
                or "LHS_RHS_DIFF_RECOVERED" in tm_res_p1.get("flags", [])
            ):
                lazy_gt_idx = len(lazy_inputs)
                sub_gt = gt_crop[:, subcrop_x:]
                if "OUT_OF_RANGE" in tm_res_p1.get("flags", []):
                    from ocr_v2.cell_reader import apply_crop_remedy
                    sub_gt = apply_crop_remedy(sub_gt, remove_border=True)
                lazy_inputs.append(sub_gt)

        lazy_preds = list(self.model.predict(lazy_inputs)) if lazy_inputs else []

        enrol_res = None
        enrol_reasons: List[str] = []
        if idx_enrol is not None:
            enrol_res, enrol_reasons = self._decode_enrolment_pred(preds[idx_enrol], fields_cfg, enrol_crop_status)

        subj_m7_res = None
        subj_res = None
        subj_reasons: List[str] = []
        if idx_subj_m7 is not None:
            subj_pair = [preds[idx_subj_m7]]
            if lazy_subj_idx is not None:
                subj_pair.append(lazy_preds[lazy_subj_idx])
            subj_m7_res = self._decode_subject_m7_preds(
                subj_pair,
                declared_code=declared_code,
                cfg=format_config,
            )
            subj_res = FieldRecognitionResult(
                field_name="subject_code",
                raw_text=subj_m7_res["raw_text"],
                parsed_value=subj_m7_res["value"],
                confidence=float(subj_m7_res["confidence"]),
                validation_flags={"pattern_valid": bool(subj_m7_res["shape_valid"]), "known_match": False, "exact_match": False},
                metadata={"matched_code": None, "edit_distance": 0, "candidate": subj_m7_res.get("advisory_read") or ""},
                needs_review=not bool(subj_m7_res["shape_valid"]),
                review_reasons=list(subj_m7_res.get("flags", [])),
            )
            subj_reasons = [f"SUBJ_{r}" for r in subj_m7_res.get("flags", [])] if not subj_m7_res.get("shape_valid") else []
        elif idx_subj_legacy is not None:
            subj_res, subj_reasons = self._decode_subject_pred(preds[idx_subj_legacy], fields_cfg)

        tm_res = None
        if extract_total_marks:
            if idx_gt is None:
                tm_res = (
                    self._decode_total_m7_preds([], False, is_clipped=gt_clipped)
                    if use_m7
                    else {"value": None, "raw_text": "", "confidence": 0.0, "flags": ["EMPTY_CROP", "needs_review"]}
                )
            elif use_m7:
                if lazy_gt_idx is not None:
                    tm_res = self._decode_total_m7_preds(
                        [preds[idx_gt], lazy_preds[lazy_gt_idx]],
                        True,
                        is_clipped=gt_clipped,
                    )
                else:
                    tm_res = tm_res_p1
            else:
                gt_p = preds[idx_gt]
                raw_tm = str(gt_p.get("rec_text", ""))
                conf_tm = float(gt_p.get("rec_score", 0.0))
                val_tm, fl_tm = parse_total_marks(raw_tm, conf_tm)
                tm_res = {"value": val_tm, "raw_text": raw_tm, "confidence": round(conf_tm, 4), "flags": fl_tm}

        return {
            "enrollment_no": enrol_res,
            "enrol_reasons": enrol_reasons,
            "subject_m7": subj_m7_res,
            "subject_code": subj_res,
            "subj_reasons": subj_reasons,
            "total_marks": tm_res,
        }


def parse_total_marks(raw_text: str, score: float) -> Tuple[Optional[int], List[str]]:
    """
    Parses handwritten grand total marks with strict arithmetic rules:
    - When '=' and readable right-hand side exist, use right-hand side.
    - When string ends with '=' or contains '.5' with no readable RHS, return None with RHS_MISSING and needs_review.
    - Honest validation: no ground-truth sum check.
    - Flag values > 70 or < 0, low confidence < 0.85, non-numeric.
    """
    flags = []
    if not raw_text or not raw_text.strip():
        return None, ["EMPTY_READ", "needs_review"]

    txt = raw_text.strip()
    if not is_digit_like_total(txt):
        return None, ["NON_NUMERIC", "needs_review"]
    txt = txt.replace("O", "0").replace("o", "0")
    txt = re.sub(r"[:;]+", "=", txt)

    if score < 0.85:
        flags.append(f"LOW_CONF_{score:.2f}")

    if "=" in txt:
        parts = txt.split("=")
        lhs = parts[0].strip()
        rhs = parts[-1].strip()

        # Check if RHS is missing / empty
        if not rhs:
            flags.extend(["RHS_MISSING", "needs_review"])
            return None, flags

        # Check if RHS contains valid digits
        rhs_digits = re.findall(r"-?\d+(?:\.\d+)?", rhs)
        if rhs_digits:
            # Handle addition in RHS e.g. 27+1
            if "+" in rhs:
                try:
                    val = sum(float(x) for x in rhs_digits)
                    int_val = int(math.floor(val + 0.5))
                    if int_val > 70 or int_val < 0:
                        flags.extend(["OUT_OF_RANGE", "needs_review"])
                        return None, flags
                    return int_val, flags
                except Exception:
                    pass

            # Extract the last integer in RHS
            rhs_str = rhs_digits[-1]
            try:
                val = float(rhs_str)
                int_val = int(math.floor(val + 0.5))
                if int_val > 70 or int_val < 0:
                    flags.extend(["OUT_OF_RANGE", "needs_review"])
                    return None, flags
                return int_val, flags
            except Exception:
                pass

        # RHS had no readable digits
        flags.extend(["RHS_MISSING", "needs_review"])
        return None, flags

    # No '=' present: if string contains '.5' with no RHS, flag RHS_MISSING
    if ".5" in txt or ",5" in txt:
        flags.extend(["RHS_MISSING", "needs_review"])
        return None, flags

    # Check for arithmetic addition without '=', e.g. 39+2
    if "+" in txt:
        add_parts = re.findall(r"-?\d+(?:\.\d+)?", txt)
        if len(add_parts) >= 2:
            val = sum(float(x) for x in add_parts)
            int_val = int(math.floor(val + 0.5))
            if int_val > 70 or int_val < 0:
                flags.extend(["OUT_OF_RANGE", "needs_review"])
                return None, flags
            return int_val, flags

    # Plain number
    m = re.findall(r"-?\d+(?:\.\d+)?", txt)
    if not m:
        flags.extend(["NON_NUMERIC", "needs_review"])
        return None, flags

    val = float(m[0])
    int_val = int(math.floor(val + 0.5))
    if int_val > 70 or int_val < 0:
        flags.extend(["OUT_OF_RANGE", "needs_review"])
        return None, flags

    if len(flags) > 0:
        flags.append("needs_review")
    return int_val, flags


# -----------------------------------------------------------------------------
# MILESTONE 7 PORTED GRAND TOTAL & SUBJECT CODE PARSERS
# -----------------------------------------------------------------------------

# Single-character lookalike map for Grand Total RHS (only entries with >= 3 DEV cell/total hits retained):
# 'O'->'0' (4 DEV cells, 28 DEV total), 'o'->'0' (4 DEV cells, 61 DEV total),
# 'S'->'5' (4 DEV totals, 35 DEV cells), 's'->'5' (1 DEV total, 12 DEV cells)
RHS_LOOKALIKE_MAP = str.maketrans({
    "O": "0", "o": "0",
    "S": "5", "s": "5",
    "Y": "4", "y": "4",
    "u": "4",
})


def _eval_lhs_expr(lhs_str: str) -> Optional[float]:
    if any(ch in lhs_str for ch in ("%", "#")):
        return None
    lhs_clean = lhs_str.translate(RHS_LOOKALIKE_MAP)
    lhs_clean = re.sub(r"^(\d{1,2})\s*[-]\s*(5)\b", r"\1.\2", lhs_clean)
    if "+" in lhs_clean:
        m_parts = re.findall(r"\d{1,2}(?:\.5)?", lhs_clean)
        if len(m_parts) >= 2:
            try:
                return sum(float(x) for x in m_parts)
            except ValueError:
                pass
    m_lhs = re.search(r"^[^\d]*(\d{1,2}(?:\.5)?)", lhs_clean)
    return float(m_lhs.group(1)) if m_lhs else None


def is_digit_like_total(s: str) -> bool:
    """Returns True only if token could represent a valid grand total mark or equation."""
    if not s or len(s) > 18:
        return False
    # Allow trailing alpha stamp immediately after parenthesized 2-char total (e.g. '85-49(54)AP' or '5-44( 5 4)AP')
    s_word_check = re.sub(r"\(\s*[0-9OoSs]\s*[0-9OoSs]\s*\)[A-Za-z]*$", "", s)
    s_word_check = re.sub(r"[^\x00-\x7F]+$", "", s_word_check).strip()
    if re.search(r"\b[A-Za-z]{2,}\b", s_word_check):
        if not ("=" in s_word_check or ":" in s_word_check):
            return False
        s_eq_mapped = s_word_check.translate(RHS_LOOKALIKE_MAP)
        if re.search(r"\b[A-Za-z]{2,}\b", s_eq_mapped):
            return False
    s_eval = s_word_check.translate(RHS_LOOKALIKE_MAP) if ("=" in s_word_check or ":" in s_word_check) else s
    allowed = set("0123456789OoSsYyu+=.:()- /\\") if ("=" in s_word_check or ":" in s_word_check) else set("0123456789OoSs+=.:()- /\\")
    non_ws = [c for c in s_word_check if not c.isspace()]
    if not non_ws:
        return False
    valid_count = sum(1 for c in non_ws if c in allowed)
    has_digit = any(c.isdigit() for c in s_eval)
    return has_digit and ((valid_count / len(non_ws)) >= 0.5)


def parse_grand_total_m7(
    raw_text: str,
    conf: float = 1.0,
    is_clipped: bool = False,
    max_total: float = 70.0,
) -> Dict[str, Any]:
    """
    Milestone 7 generic Grand Total parser:
    - Clipped check -> TOTAL_CLIPPED, value=None, rescan_recommended=True.
    - Equation grammar -> normalizes '=' (':', '-', '2', 'z'), strips circles/parens, maps lookalikes on RHS.
    - Round-half-up suggestion -> when LHS ends in '.5' and RHS is missing -> value=None, suggestion=round_half_up(LHS), flag SUGGESTION_ONLY.
    """
    flags = []
    if is_clipped:
        return {
            "value": None,
            "suggestion": None,
            "raw_text": raw_text,
            "confidence": round(float(conf), 4),
            "flags": ["TOTAL_CLIPPED", "needs_review"],
            "rescan_recommended": True,
        }

    s = str(raw_text or "").strip()
    if not s:
        return {
            "value": None,
            "suggestion": None,
            "raw_text": raw_text,
            "confidence": round(float(conf), 4),
            "flags": ["EMPTY", "RHS_MISSING", "needs_review"],
            "rescan_recommended": False,
        }

    if not is_digit_like_total(s):
        return {
            "value": None,
            "suggestion": None,
            "raw_text": raw_text,
            "confidence": round(float(conf), 4),
            "flags": ["NON_NUMERIC", "needs_review"],
            "rescan_recommended": False,
        }

    s_clean = re.sub(r"[^\x00-\x7F]+$", "", s).strip()
    m_single_alpha = (
        re.fullmatch(r"\s*\d\s*([A-Za-z]+)\s*", s_clean)
        or re.fullmatch(r"\s*([A-Za-z]+)\s*\d\s*", s_clean)
    ) if "=" not in s_clean else None
    if m_single_alpha and re.sub(r"[OoSs]", "", m_single_alpha.group(1)):
        return {
            "value": None,
            "suggestion": None,
            "raw_text": raw_text,
            "confidence": round(float(conf), 4),
            "flags": ["NON_NUMERIC", "UNMAPPED_ALPHA", "needs_review"],
            "rescan_recommended": False,
        }

    # Reject single-stroke vertical border noise (e.g. '|' -> '1' at ultra-low confidence on blank boxes)
    if float(conf) < 0.35 and len(re.sub(r"\s+", "", s_clean)) == 1:
        return {
            "value": None,
            "suggestion": None,
            "raw_text": raw_text,
            "confidence": round(float(conf), 4),
            "flags": ["LOW_CONFIDENCE", "NOISE_REJECTED", "needs_review"],
            "rescan_recommended": False,
        }

    s_norm = s_clean.replace(",", ".")
    has_eq_sep = ("=" in s_norm) or (":" in s_norm)
    s_digit_check = s_norm.translate(RHS_LOOKALIKE_MAP) if has_eq_sep else s_norm
    if not re.search(r"\d", s_digit_check):
        return {
            "value": None,
            "suggestion": None,
            "raw_text": raw_text,
            "confidence": round(float(conf), 4),
            "flags": ["NO_DIGIT_FOUND", "needs_review"],
            "rescan_recommended": False,
        }

    def _fix_concat_half(m):
        lhs_f = float(m.group(1))
        rhs_i = int(m.group(2))
        if rhs_i >= 10 and rhs_i == int(math.floor(lhs_f + 0.5)):
            return f"{m.group(1)}={m.group(2)}"
        return m.group(0)

    def _fix_half_rounded_sep(m):
        lhs_f = float(m.group(1))
        rhs_i = int(m.group(2))
        if abs(rhs_i - lhs_f) <= 1.0 or rhs_i == int(math.floor(lhs_f + 0.5)):
            return f"{m.group(1)}={m.group(2)}"
        return m.group(0)

    s_norm = re.sub(r"(\d{1,2}\.5)(\d{2})\b", _fix_concat_half, s_norm)
    s_norm = re.sub(r"(\d{1,2}\.5)[1267zZ\-/|](\d{1,2})\b", _fix_half_rounded_sep, s_norm)
    s_norm = re.sub(r"(\d{1,2}):5\s*=", r"\1.5=", s_norm)
    s_norm = s_norm.replace(":", "=")

    if "=" not in s_norm:
        m_paren = re.search(r"\(\s*([0-9OoSs])\s*([0-9OoSs])\s*\)[A-Za-z]*$", s_norm)
        if m_paren:
            cand_p = (m_paren.group(1) + m_paren.group(2)).translate(RHS_LOOKALIKE_MAP)
            if re.match(r"^\d{2}$", cand_p) and 0 <= int(cand_p) <= max_total:
                s_norm = s_norm[:m_paren.start()] + "=" + cand_p

    if "=" in s_norm:
        parts = s_norm.split("=")
        lhs_str = parts[0].strip()
        rhs_str = parts[-1].strip()
        lhs_val = _eval_lhs_expr(lhs_str)

        rhs_stripped = re.sub(r"[\(\)\[\]\{\}/\\]", " ", rhs_str).strip()
        rhs_mapped = rhs_stripped.translate(RHS_LOOKALIKE_MAP)
        if re.search(r"[a-zA-Z]", rhs_mapped):
            flags.append("UNMAPPED_ALPHA")
            flags.append("needs_review")
        m_rhs = re.findall(r"\d+(?:\.\d+)?", rhs_mapped)

        if m_rhs:
            try:
                r_val = float(m_rhs[-1])
                # Check suffix and prefix digits when r_val > max_total (e.g. '128' or '434318' -> '28'/'43')
                if r_val > max_total and len(m_rhs[-1]) >= 3:
                    for cand_s in (m_rhs[-1][-2:], m_rhs[-1][:2]):
                        cand_v = float(cand_s)
                        if 0.0 < cand_v <= max_total and lhs_val is not None and abs(cand_v - lhs_val) <= 2.0:
                            r_val = cand_v
                            break
                if r_val <= 0.0:
                    return {
                        "value": None,
                        "suggestion": None,
                        "raw_text": raw_text,
                        "confidence": round(float(conf), 4),
                        "flags": ["ZERO_TOTAL_REJECTED", "needs_review"],
                        "rescan_recommended": False,
                    }
                if 0.0 < r_val <= max_total and abs(r_val - round(r_val)) < 1e-4:
                    if lhs_val is not None and 10.0 <= lhs_val <= max_total and abs(r_val - lhs_val) > 2.0:
                        sug = int(math.floor(lhs_val + 0.5))
                        if len(m_rhs[-1]) == 1 and int(r_val) == (sug // 10) and abs(lhs_val - math.floor(lhs_val) - 0.5) < 1e-4:
                            flags.append("RHS_TRUNCATED_RECOVERED")
                            flags.append("needs_review")
                            return {
                                "value": sug,
                                "suggestion": sug,
                                "raw_text": raw_text,
                                "confidence": round(float(conf), 4),
                                "flags": flags,
                                "rescan_recommended": False,
                            }
                        # P2: Relax LHS/RHS mismatch when RHS is high-conf 2-digit mark sharing a digit with LHS
                        lhs_i_str = f"{int(lhs_val):02d}"
                        rhs_i_str = f"{int(r_val):02d}"
                        one_digit_match = (lhs_i_str[0] == rhs_i_str[0]) or (lhs_i_str[1] == rhs_i_str[1])
                        if 10.0 <= r_val <= max_total and conf >= 0.75 and abs(r_val - lhs_val) <= 10.0 and one_digit_match:
                            flags.append("LHS_RHS_DIFF_RECOVERED")
                            flags.append("needs_review")
                            return {
                                "value": int(round(r_val)),
                                "suggestion": int(round(r_val)),
                                "raw_text": raw_text,
                                "confidence": round(float(conf), 4),
                                "flags": flags,
                                "rescan_recommended": False,
                            }
                        return {
                            "value": None,
                            "suggestion": sug,
                            "raw_text": raw_text,
                            "confidence": round(float(conf), 4),
                            "flags": ["RHS_MISSING", "SUGGESTION_ONLY", "needs_review"],
                            "rescan_recommended": False,
                        }
                    if lhs_val is None:
                        flags.append("LHS_UNPARSED")
                        flags.append("needs_review")
                    if conf < 0.55:
                        flags.append("LOW_CONFIDENCE")
                        flags.append("needs_review")
                    return {
                        "value": int(round(r_val)),
                        "suggestion": int(round(r_val)),
                        "raw_text": raw_text,
                        "confidence": round(float(conf), 4),
                        "flags": flags,
                        "rescan_recommended": False,
                    }
            except ValueError:
                pass

        if lhs_val is not None and abs((lhs_val - math.floor(lhs_val)) - 0.5) < 1e-4:
            sug = int(math.floor(lhs_val + 0.5))
            return {
                "value": None,
                "suggestion": sug,
                "raw_text": raw_text,
                "confidence": round(float(conf), 4),
                "flags": ["RHS_MISSING", "SUGGESTION_ONLY", "needs_review"],
                "rescan_recommended": False,
            }

        return {
            "value": None,
            "suggestion": int(math.floor(lhs_val + 0.5)) if lhs_val is not None else None,
            "raw_text": raw_text,
            "confidence": round(float(conf), 4),
            "flags": ["RHS_MISSING", "needs_review"],
            "rescan_recommended": False,
        }

    s_mapped = re.sub(r"[\(\)\[\]\{\}]", "", s_norm).translate(RHS_LOOKALIKE_MAP)
    if re.search(r"[A-Za-z]", s_mapped):
        return {
            "value": None,
            "suggestion": None,
            "raw_text": raw_text,
            "confidence": round(float(conf), 4),
            "flags": ["NON_NUMERIC", "UNMAPPED_ALPHA", "needs_review"],
            "rescan_recommended": False,
        }
    m_all = re.findall(r"\d+(?:\.\d+)?", s_mapped)
    if not m_all:
        return {
            "value": None,
            "suggestion": None,
            "raw_text": raw_text,
            "confidence": round(float(conf), 4),
            "flags": ["NON_NUMERIC", "RHS_MISSING", "needs_review"],
            "rescan_recommended": False,
        }

    if len(m_all) >= 2:
        try:
            v_first = float(m_all[0])
            v_last = float(m_all[-1])
            if abs(v_last - round(v_last)) < 1e-4 and 0 <= v_last <= max_total and abs(v_last - v_first) <= 2.0:
                return {
                    "value": int(round(v_last)),
                    "suggestion": int(round(v_last)),
                    "raw_text": raw_text,
                    "confidence": round(float(conf), 4),
                    "flags": flags,
                    "rescan_recommended": False,
                }
        except ValueError:
            pass

    val_single = float(m_all[0])
    if abs((val_single - math.floor(val_single)) - 0.5) < 1e-4:
        sug = int(math.floor(val_single + 0.5))
        return {
            "value": None,
            "suggestion": sug,
            "raw_text": raw_text,
            "confidence": round(float(conf), 4),
            "flags": ["RHS_MISSING", "SUGGESTION_ONLY", "needs_review"],
            "rescan_recommended": False,
        }

    if val_single <= 0.0:
        return {
            "value": None,
            "suggestion": None,
            "raw_text": raw_text,
            "confidence": round(float(conf), 4),
            "flags": ["ZERO_TOTAL_REJECTED", "needs_review"],
            "rescan_recommended": False,
        }

    if 0.0 < val_single <= max_total and abs(val_single - round(val_single)) < 1e-4:
        if conf < 0.55:
            flags.append("LOW_CONFIDENCE")
            flags.append("needs_review")
        return {
            "value": int(round(val_single)),
            "suggestion": int(round(val_single)),
            "raw_text": raw_text,
            "confidence": round(float(conf), 4),
            "flags": flags,
            "rescan_recommended": False,
        }

    return {
        "value": None,
        "suggestion": None,
        "raw_text": raw_text,
        "confidence": round(float(conf), 4),
        "flags": ["OUT_OF_RANGE", "needs_review"],
        "rescan_recommended": False,
    }


# Single-character lookalike map for Subject Code 5-digit tail (only entries with >= 3 DEV Subject Code hits retained):
# 'O'->'0' (24 DEV), 'o'->'0' (57 DEV), 'C'->'0' (116 DEV), 'U'->'0' (5 DEV),
# 'I'->'1' (34 DEV), 'l'->'1' (11 DEV), 'i'->'1' (62 DEV), 't'->'1' (63 DEV), 'L'->'1' (14 DEV), 'J'->'1' (5 DEV), 'T'->'1' (128 DEV),
# 'Z'->'2' (20 DEV), 'z'->'2' (51 DEV), 'E'->'3' (26 DEV), 'A'->'4' (9 DEV), 'h'->'4' (57 DEV),
# 'S'->'5' (28 DEV), 's'->'5' (9 DEV), 'G'->'6' (9 DEV), 'g'->'9' (57 DEV)
SUBJ_DIGIT_MAP = str.maketrans({
    "O": "0", "o": "0", "C": "0", "U": "0", "D": "0",
    "I": "1", "l": "1", "i": "1", "t": "1", "L": "1", "J": "1", "T": "1",
    "Z": "2", "z": "2", "Q": "2",
    "E": "3",
    "A": "4", "h": "4",
    "S": "5", "s": "5",
    "G": "6",
    "g": "9",
})


def parse_subject_code_shape_grammar(
    raw_text: str,
    cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[str], bool]:
    """
    Generalized subject code shape grammar: [A-Z]{2} + 5 digits with single-character
    lookalike map and slash-separated dual-code handling (e.g. CT20005/CT20004 -> CT20005).
    Does NOT snap to a list of known codes.
    Returns (parsed_code, is_shape_valid).
    """
    if not raw_text:
        return None, False
    s_raw = str(raw_text).strip()
    if re.search(
        r"\b(?:instructions|examination|btech|total|pages|sgsits|nomenclature|subject|object|oriented|internet|technology|database|structure)\b",
        s_raw,
        re.IGNORECASE,
    ):
        return None, False

    if cfg and "fields" in cfg:
        sc_cfg = cfg.get("fields", {}).get("subject_code", {}).get("m7_single_line_crop", {})
    else:
        sc_cfg = cfg or {}
    default_prefix = str(sc_cfg.get("shape_grammar_prefix", "CT"))
    n_digits = int(sc_cfg.get("shape_grammar_digits", 5))
    shape_pat = str(sc_cfg.get("shape_pattern", rf"([A-Z0-9]{{2}})([A-Z0-9]{{{n_digits}}})"))
    digit_pat = rf"^\d{{{n_digits}}}$"

    def _match_clean_subject_code(clean: str, raw_tok: str = "", prefer_rtl: bool = False) -> Tuple[Optional[str], bool]:
        if (
            not clean
            or re.match(r"^[A-Z0-9]{2}[0-9OoSs]{4}T$", clean)
            or re.search(r"CT[0-9OoSs]{4}T$", clean)
            or re.match(r"^[EL]?CT\d{4}T?$", clean)
        ):
            return None, False

        # 1. Exact 'CT' prefix + 5 lookalike digits FIRST (prevents '01...' inside '1018CT...' matching [CGO0][TI1L7])
        m_exact_all = re.findall(rf"CT([A-Z0-9]{{{n_digits}}})", clean)
        if m_exact_all:
            candidates = list(reversed(m_exact_all)) if (prefer_rtl and len(m_exact_all) >= 2) else m_exact_all
            for cand_tail in candidates:
                tail_digits = cand_tail.translate(SUBJ_DIGIT_MAP)
                if re.match(digit_pat, tail_digits):
                    return default_prefix + tail_digits, True

        # 2. Paren-T prefix e.g. '(T20002' before punctuation stripping removes '('
        if raw_tok:
            m_paren_t = re.search(rf"\([TI1L7]([A-Z0-9]{{{n_digits}}})", re.sub(r"\s+", "", raw_tok).upper())
            if m_paren_t:
                tail_digits = m_paren_t.group(1).translate(SUBJ_DIGIT_MAP)
                if re.match(digit_pat, tail_digits):
                    return default_prefix + tail_digits, True

        # 3. Fuzzy lookalike 'CT' prefix
        m_ct = re.search(rf"[CGO0][TI1L7]([A-Z0-9]{{{n_digits}}})", clean)
        if m_ct:
            tail_digits = m_ct.group(1).translate(SUBJ_DIGIT_MAP)
            if re.match(digit_pat, tail_digits):
                return default_prefix + tail_digits, True

        if len(clean) < n_digits + 2:
            return None, False

        # General 2-alpha department prefix + 5-digit tail (require >=4 true digits so prose never fakes a code)
        m_gen = re.search(shape_pat, clean)
        if m_gen:
            if m_gen.lastindex and m_gen.lastindex >= 2:
                raw_pref = m_gen.group(1)
                tail_raw = m_gen.group(2)
                if raw_pref.isalpha() and sum(c.isdigit() for c in tail_raw) >= 4:
                    tail_digits = tail_raw.translate(SUBJ_DIGIT_MAP)
                    if re.match(digit_pat, tail_digits):
                        return raw_pref + tail_digits, True
            else:
                tail_raw = m_gen.group(1) if m_gen.lastindex and m_gen.lastindex >= 1 else clean[-n_digits:]
                tail_digits = tail_raw.translate(SUBJ_DIGIT_MAP)
                if re.match(digit_pat, tail_digits):
                    return default_prefix + tail_digits, True

        if len(clean) >= (n_digits + 2) and clean[:2].isalpha() and sum(c.isdigit() for c in clean[2:2 + n_digits]) >= 4:
            tail_digits = clean[2:2 + n_digits].translate(SUBJ_DIGIT_MAP)
            if re.match(digit_pat, tail_digits):
                return clean[:2] + tail_digits, True

        return None, False

    # Handle slash/comma-separated subject codes (e.g. 'CT20005/CT20004') leftmost-first
    has_slash_sep = bool(re.search(r"[/,|;]", s_raw))
    if has_slash_sep:
        tokens = [t for t in re.split(r"[/,|;]+", s_raw) if t.strip()]
    else:
        ws_tokens = [re.sub(r"[^A-Za-z0-9]", "", st).upper() for st in s_raw.split()]
        ws_tokens = [st for st in ws_tokens if st]
        # When space-separated double writes exist (e.g. 'CT20302 CT20002T'), check right-to-left
        if sum(1 for st in ws_tokens if len(st) >= (n_digits + 2)) >= 2:
            tokens = list(reversed(ws_tokens))
        else:
            tokens = [s_raw]

    for tok in tokens:
        clean = re.sub(r"[^A-Za-z0-9]", "", tok).upper()
        matched_code, ok = _match_clean_subject_code(clean, tok, prefer_rtl=not has_slash_sep)
        if ok:
            return matched_code, True

    return None, False




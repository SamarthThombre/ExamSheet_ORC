"""
ocr_v2.review: Batch review signals and rescan vs review classification semantics.
Operates on batches of cover sheets for a single exam/format.
Supports duplicate enrolment detection, optional roster validation,
missing-from-batch tracking, and strict distinction between rescan_recommended
(physical scan failure) and needs_review (advisory review).
"""

from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional, Set, Tuple
from collections import Counter
import re


# -----------------------------------------------------------------------------
# SEMANTIC FLAG CLASSIFICATION RULES
# -----------------------------------------------------------------------------
# Based on tune-set empirical evidence:
# 1. Physical scan defect (accuracy <= 25% on tune):
#    - COMB_TOUCHES_PAGE_EDGE (0/1 = 0% accuracy)
#    - COMB_DETECTION_FAILED (0% accuracy)
#    - CROP_EMPTY (0% accuracy)
#    - EXCESSIVE_SKEW > 15.0 deg (severe scan distortion)
#    -> RESCAN_RECOMMENDED = True (and needs_review = True)
#
# 2. Advisory review (accuracy >= 75% on tune, or validation check):
#    - COMB_NOT_FULLY_DETECTED (4/4 = 100% accuracy on tune)
#    - LOW_COMB_QUALITY (4/4 = 100% accuracy on tune)
#    - EXCESSIVE_SKEW (4.0 to 15.0 deg, 3/4 = 75% accuracy on tune)
#    - LOW_CONFIDENCE (< 0.85, 15/18 = 83.3% accuracy on tune)
#    - INVALID_PREFIX
#    - INVALID_LENGTH
#    - ROLL_OUT_OF_RANGE
#    - DUPLICATE_ENROLMENT
#    - READ_NOT_IN_ROSTER
#    -> needs_review = True, rescan_recommended = False
# -----------------------------------------------------------------------------

RESCAN_FLAG_PATTERNS = [
    r"COMB_TOUCHES_PAGE_EDGE",
    r"COMB_DETECTION_FAILED",
    r"CROP_EMPTY",
    r"EXCESSIVE_SKEW_(?:1[5-9]|[2-9]\d|\d{3,})",  # Skew > 15 deg
    r"PAGE_CUT_OFF_OR_UNRECOGNISED",
]

ADVISORY_FLAG_PATTERNS = [
    r"COMB_NOT_FULLY_DETECTED",
    r"LOW_COMB_QUALITY",
    r"EXCESSIVE_SKEW",
    r"PAGE_ROTATED_180",
    r"LOW_CONFIDENCE",
    r"INVALID_PREFIX",
    r"INVALID_LENGTH",
    r"ROLL_OUT_OF_RANGE",
    r"ROLL_OUTLIER",
    r"COHORT_OUTLIER",
    r"DUPLICATE_ENROLMENT",
    r"READ_NOT_IN_ROSTER",
]


def classify_flags(reasons: List[str]) -> Tuple[bool, bool, List[str]]:
    """
    Separates a list of review reasons into:
      (rescan_recommended, needs_review, cleaned_reasons)
    """
    if not reasons:
        return False, False, []

    # Clean and deduplicate reasons, removing legacy 'RESCAN_RECOMMENDED: ' prefixes
    cleaned_reasons = []
    seen = set()
    for r in reasons:
        norm = re.sub(r"^RESCAN_RECOMMENDED:\s*", "", str(r).strip())
        if norm and norm not in seen:
            seen.add(norm)
            cleaned_reasons.append(norm)

    is_rescan = False
    for r in cleaned_reasons:
        for pat in RESCAN_FLAG_PATTERNS:
            if re.search(pat, r):
                is_rescan = True
                break
        if is_rescan:
            break

    is_review = is_rescan or (len(cleaned_reasons) > 0)
    return is_rescan, is_review, cleaned_reasons


@dataclass
class BatchReviewResult:
    """Batch-level review output."""
    total_sheets: int
    flagged_sheets: int
    rescan_count: int
    duplicate_enrolments: Dict[str, List[str]] = field(default_factory=dict)
    roster_provided: bool = False
    missing_from_batch: List[str] = field(default_factory=list)
    sheets: List[Dict[str, Any]] = field(default_factory=list)


class BatchReviewManager:
    """Applies bundle-level review signals: duplicate enrolment and optional roster checks."""

    def __init__(self):
        pass

    @staticmethod
    def _extract_enrol_str(s: Dict[str, Any]) -> str:
        enrol_val = None
        if "enrolment" in s and isinstance(s["enrolment"], dict):
            enrol_val = s["enrolment"].get("value")
        elif "pred_enrol" in s:
            enrol_val = s.get("pred_enrol")
        elif "enrollment_no" in s:
            enrol_val = s.get("enrollment_no")
        return str(enrol_val).strip() if enrol_val is not None else ""

    @staticmethod
    def _is_batch_corroborated_low_conf(s: Dict[str, Any], clean_reasons: List[str], sheet_count: int) -> bool:
        """
        Permits batch-corroborated Enrolment LOW_CONFIDENCE (0.72..0.84) to resolve as clean
        when cohort/serial/uniqueness checks and Q1-Q5 + Total marks_sum == AGREE all confirm it.
        Single-sheet (< 5) evaluation stays strictly conservative.
        """
        if sheet_count < 5 or not clean_reasons:
            return False
        enrol = s.get("enrolment")
        if not isinstance(enrol, dict):
            return False
        if float(enrol.get("confidence", 0.0)) < 0.72:
            return False
        if any(not re.match(r"^(?:ENROL_)?LOW_CONFIDENCE_\d+\.\d+$", r) for r in clean_reasons):
            return False
        ms = s.get("marks_sum")
        if not isinstance(ms, dict) or ms.get("status") != "AGREE":
            return False
        q_list = s.get("q_marks") or s.get("question_marks") or []
        if len(q_list) != 5 or any(q.get("value") is None or bool(q.get("flags")) for q in q_list):
            return False
        tm = s.get("total_marks") or {}
        if tm.get("value") is None or "needs_review" in (tm.get("flags") or []):
            return False
        return True

    def evaluate_batch(
        self,
        sheets: List[Dict[str, Any]],
        roster: Optional[List[str]] = None,
        roll_range: Optional[Tuple[int, int]] = None,
    ) -> BatchReviewResult:
        """
        Evaluates batch-level review signals:
        1. Duplicate enrolment: sheets sharing identical predicted enrolment get DUPLICATE_ENROLMENT.
        2. Cohort-year & roll plausibility checks: COHORT_OUTLIER and ROLL_OUTLIER (leading-digit,
           cluster deviation, or outside roll_range).
        3. Optional roster: sheets not in roster get READ_NOT_IN_ROSTER.
        4. Batch-corroborated clean-AGREE handling & rescan_recommended vs needs_review classification.
        """
        if not sheets:
            return BatchReviewResult(
                total_sheets=0,
                flagged_sheets=0,
                rescan_count=0,
                duplicate_enrolments={},
                roster_provided=bool(roster),
                missing_from_batch=list(roster) if roster else [],
                sheets=[],
            )

        updated_sheets: List[Dict[str, Any]] = []
        enrol_map: Dict[str, List[int]] = {}
        sheet_cohorts: Dict[int, int] = {}
        sheet_serials: Dict[int, str] = {}

        # 1. Collect predicted enrolments, cohorts, and 4-digit roll serials
        for idx, s in enumerate(sheets):
            s_copy = dict(s)
            updated_sheets.append(s_copy)
            enrol_str = self._extract_enrol_str(s_copy)
            if enrol_str:
                enrol_map.setdefault(enrol_str, []).append(idx)
                m_coh = re.match(r"^[0-9A-Za-z]{6}(\d{2})(\d{4})$", enrol_str)
                if m_coh:
                    sheet_cohorts[idx] = int(m_coh.group(1))
                    sheet_serials[idx] = m_coh.group(2)
                else:
                    m_ser = re.search(r"(\d{4})$", enrol_str)
                    if m_ser:
                        sheet_serials[idx] = m_ser.group(1)

        # 2. Duplicate detection
        duplicate_map: Dict[str, List[str]] = {}
        for enrol_str, idx_list in enrol_map.items():
            if len(idx_list) > 1:
                sheet_names = [
                    updated_sheets[i].get("filename") or updated_sheets[i].get("sheet_name") or f"sheet_{i}"
                    for i in idx_list
                ]
                duplicate_map[enrol_str] = sheet_names
                for i in idx_list:
                    self._add_sheet_reason(updated_sheets[i], "DUPLICATE_ENROLMENT")

        # 3a. Batch cohort-year plausibility check (COHORT_OUTLIER)
        if len(sheet_cohorts) >= 5:
            coh_counts = Counter(sheet_cohorts.values())
            dom_yr, dom_cnt = coh_counts.most_common(1)[0]
            if (dom_cnt / float(len(sheet_cohorts))) >= 0.60:
                for idx, yr in sheet_cohorts.items():
                    if yr > dom_yr or yr < (dom_yr - 4):
                        self._add_sheet_reason(updated_sheets[idx], "COHORT_OUTLIER")

        # 3b. Batch roll plausibility check (ROLL_OUTLIER)
        serials = list(sheet_serials.values())
        lead_ratio = 0.0
        top_digit = ""
        med_tail = 0
        max_cluster_dev = 0
        use_cluster_check = len(serials) >= 5
        if len(serials) >= 3:
            leading_digits = [ser[0] for ser in serials]
            top_digit, top_count = Counter(leading_digits).most_common(1)[0]
            lead_ratio = top_count / float(len(serials))
        if use_cluster_check:
            sorted_tails = sorted(int(ser) for ser in serials)
            n_t = len(sorted_tails)
            med_tail = sorted_tails[n_t // 2]
            q1 = sorted_tails[n_t // 4]
            q3 = sorted_tails[(3 * n_t) // 4]
            max_cluster_dev = max(200, int(round(3.0 * (q3 - q1))))

        if len(serials) >= 3 or roll_range:
            for idx, ser in sheet_serials.items():
                is_outlier = False
                if len(serials) >= 3 and lead_ratio >= 0.90 and ser[0] != top_digit:
                    is_outlier = True
                try:
                    val_int = int(ser)
                except ValueError:
                    val_int = None
                if val_int is not None:
                    if use_cluster_check and abs(val_int - med_tail) > max_cluster_dev:
                        is_outlier = True
                    if roll_range and len(roll_range) == 2:
                        if val_int < roll_range[0] or val_int > roll_range[1]:
                            is_outlier = True
                if is_outlier:
                    self._add_sheet_reason(updated_sheets[idx], "ROLL_OUTLIER")

        # 4. Optional roster check
        roster_set: Optional[Set[str]] = set(roster) if roster else None
        seen_roster_entries: Set[str] = set()

        if roster_set is not None:
            for s in updated_sheets:
                enrol_str = self._extract_enrol_str(s)
                if enrol_str and enrol_str in roster_set:
                    seen_roster_entries.add(enrol_str)
                else:
                    self._add_sheet_reason(s, "READ_NOT_IN_ROSTER")

            missing_from_batch = sorted(list(roster_set - seen_roster_entries))
        else:
            missing_from_batch = []

        # 5. Finalize per-sheet rescan_recommended vs needs_review
        flagged_count = 0
        rescan_count = 0
        n_sheets = len(updated_sheets)

        for s in updated_sheets:
            reasons = self._get_sheet_reasons(s)
            rescan, review, clean_reasons = classify_flags(reasons)
            if (not rescan) and self._is_batch_corroborated_low_conf(s, clean_reasons, n_sheets):
                clean_reasons = []
                review = False
                if "enrolment" in s and isinstance(s["enrolment"], dict):
                    s["enrolment"]["review_reasons"] = []
                    s["enrolment"]["needs_review"] = False
            elif "enrolment" in s and isinstance(s["enrolment"], dict):
                e_reasons = s["enrolment"].get("review_reasons", [])
                e_rescan, e_review, e_clean = classify_flags(e_reasons)
                s["enrolment"]["rescan_recommended"] = e_rescan
                s["enrolment"]["needs_review"] = e_review
                s["enrolment"]["review_reasons"] = e_clean

            s["rescan_recommended"] = rescan
            s["needs_review"] = review
            s["review_reasons"] = clean_reasons

            if "alignment" in s and isinstance(s["alignment"], dict):
                a_reasons = s["alignment"].get("review_reasons", [])
                a_rescan, a_review, a_clean = classify_flags(a_reasons)
                s["alignment"]["rescan_recommended"] = a_rescan
                s["alignment"]["needs_review"] = a_review
                s["alignment"]["review_reasons"] = a_clean

            if review:
                flagged_count += 1
            if rescan:
                rescan_count += 1

        return BatchReviewResult(
            total_sheets=len(updated_sheets),
            flagged_sheets=flagged_count,
            rescan_count=rescan_count,
            duplicate_enrolments=duplicate_map,
            roster_provided=bool(roster),
            missing_from_batch=missing_from_batch,
            sheets=updated_sheets,
        )

    def _get_sheet_reasons(self, s: Dict[str, Any]) -> List[str]:
        reasons = list(s.get("review_reasons", []))
        if "alignment" in s and isinstance(s["alignment"], dict):
            reasons.extend(s["alignment"].get("review_reasons", []))
        if "enrolment" in s and isinstance(s["enrolment"], dict):
            reasons.extend(s["enrolment"].get("review_reasons", []))
        if "subject_code" in s and isinstance(s["subject_code"], dict):
            reasons.extend(s["subject_code"].get("review_reasons", []))
        return reasons

    def _add_sheet_reason(self, s: Dict[str, Any], reason: str) -> None:
        reasons = s.setdefault("review_reasons", [])
        if reason not in reasons:
            reasons.append(reason)
        if "enrolment" in s and isinstance(s["enrolment"], dict):
            e_reasons = s["enrolment"].setdefault("review_reasons", [])
            if reason not in e_reasons:
                e_reasons.append(reason)

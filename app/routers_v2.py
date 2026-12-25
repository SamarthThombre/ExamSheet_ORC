"""
app.routers_v2: FastAPI router for OCR v2 pipeline.
Provides /v2/predict and /v2/batch endpoints using ocr_v2 package.
"""

from typing import List, Optional, Dict, Any
from pathlib import Path
from dataclasses import asdict
from datetime import datetime, timezone
import gc
import json
import re
import shutil
import tempfile
import threading
import time
import logging
import os
import sys
import base64
import cv2

from fastapi import APIRouter, File, UploadFile, Form, HTTPException, Depends, Request, status
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
import numpy as np

from app.config import settings
from app.auth import KeyInfo, get_current_key, require_admin
from app.validators import (
    validate_content_type,
    validate_magic_bytes,
    validate_file_size,
    validate_image_dimensions_and_decode,
    validate_batch_file_count,
    rate_limiter,
)
from ocr_v2.normalise import PageNormaliser
from ocr_v2.page_localiser import PageLocaliser
from ocr_v2.fields import FieldCropper, extract_total_crop_m7, check_total_clipped, crop_subject_code_single_line
from ocr_v2.reader import BatchedONNXReader
from ocr_v2.batch import BatchSubjectCodeConsensus
from ocr_v2.review import BatchReviewManager, classify_flags
from ocr_v2.table import DualAnchorTableDetector
from ocr_v2.cell_reader import (
    SharedCellReader,
    parse_question_cell,
    compute_sum_status,
    compute_sum_based_suggestion,
    compute_q_cell_suggestions,
    compute_total_suggestion_from_cells,
    get_ort_session,
    detect_visual_stacked_fraction,
    detect_crossed_out_cell,
    parse_question_cell_m7,
    compute_ctc_top2_margin,
    check_unreadable_signals,
    apply_crop_remedy,
)

import yaml


logger = logging.getLogger("api.v2")

router = APIRouter(prefix="/v2", tags=["OCR v2"])

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png"}


class OCRv2Pipeline:
    """Holds singleton instances for OCR v2 processing."""

    def __init__(self):
        logger.info("Initializing OCR v2 pipeline components...")
        self.normaliser = PageNormaliser()
        self.localiser = PageLocaliser()
        self.configs = {}
        config_dir = settings.BUNDLE_DIR / "configs" / "formats"
        for f in config_dir.glob("*.yaml"):
            with open(f, "r", encoding="utf-8") as fp:
                data = yaml.safe_load(fp)
                if "format_id" in data:
                    self.configs[data["format_id"]] = data
        self.cropper = FieldCropper()
        self.reader = BatchedONNXReader()
        self.consensus = BatchSubjectCodeConsensus()
        self.review_manager = BatchReviewManager()
        self.table_detector = DualAnchorTableDetector()
        self.cell_reader = SharedCellReader()
        ort_threads = int(os.getenv("ORT_THREADS", str(settings.ORT_THREADS)))
        self.ort_session = get_ort_session(threads=ort_threads)
        logger.info("OCR v2 pipeline components initialized successfully.")



_pipeline_instance: Optional[OCRv2Pipeline] = None
_pipeline_lock = threading.Lock()
_gc_lock = threading.Lock()
_gc_counter = 0


def get_pipeline() -> OCRv2Pipeline:
    global _pipeline_instance
    if _pipeline_instance is None:
        with _pipeline_lock:
            if _pipeline_instance is None:
                _pipeline_instance = OCRv2Pipeline()
    return _pipeline_instance


def _maybe_trim_memory() -> None:
    """Amortize GC and heap trimming every 10 sheets to reduce per-request latency."""
    global _gc_counter
    with _gc_lock:
        _gc_counter += 1
        should_collect = (_gc_counter % 10 == 0)
    if should_collect:
        gc.collect()
        try:
            import ctypes
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass


def _norm_box(x1: float, y1: float, x2: float, y2: float, w: int, h: int) -> Optional[List[float]]:
    """Normalizes pixel coordinates (x1, y1, x2, y2) into [0..1] clamped fractions."""
    if w <= 0 or h <= 0 or x2 <= x1 or y2 <= y1:
        return None
    return [
        round(max(0.0, min(1.0, float(x1) / w)), 4),
        round(max(0.0, min(1.0, float(y1) / h)), 4),
        round(max(0.0, min(1.0, float(x2) / w)), 4),
        round(max(0.0, min(1.0, float(y2) / h)), 4),
    ]


def _build_unrecognised_sheet_response(
    filename: str,
    page_status_val: str,
    page_conf_val: Optional[float],
    page_quad_val: Any,
    layout_confidence: float,
    rescan_rec: bool,
    needs_rev: bool,
    reasons_clean: List[str],
    field_reasons: List[str],
    extract_total_marks: bool,
    t_decode: float,
    t_loc: float,
    t_fmt: float,
    t_align: float = 0.0,
) -> Dict[str, Any]:
    """Builds standardized UNKNOWN / unrecognised API response for fast pre-gate exits."""
    return {
        "filename": filename,
        "format_id": "UNKNOWN",
        "detected_format": "UNKNOWN",
        "layout_confidence": round(float(layout_confidence), 4),
        "page_status": page_status_val,
        "page_confidence": page_conf_val,
        "page_quad": page_quad_val,
        "rescan_recommended": rescan_rec,
        "needs_review": needs_rev,
        "review_reasons": reasons_clean,
        "overall_needs_review": needs_rev,
        "enrolment": {
            "value": None,
            "raw_text": "",
            "confidence": 0.0,
            "char_confidences": [],
            "needs_review": True,
            "rescan_recommended": True,
            "review_reasons": list(field_reasons),
        },
        "subject_code": {
            "value": None,
            "raw_text": "",
            "confidence": 0.0,
            "matched_code": None,
            "needs_review": True,
            "rescan_recommended": True,
            "review_reasons": list(field_reasons),
        },
        "total_marks": {
            "value": None,
            "raw_text": "",
            "confidence": 0.0,
            "flags": list(field_reasons),
        } if extract_total_marks else {"status": "SKIPPED"},
        "alignment": {
            "dx": 0.0,
            "dy": 0.0,
            "rot_deg": 0.0,
            "quality_score": 0.0,
            "needs_review": True,
            "rescan_recommended": True,
            "review_reasons": list(field_reasons),
        },
        "latency_ms": {
            "decode": round(t_decode, 2),
            "page_localise": round(t_loc, 2),
            "format_detect": round(t_fmt, 2),
            "normalise": round(t_align, 2),
            "crop": 0.0,
            "read": 0.0,
            "total": round(t_decode + t_loc + t_fmt + t_align, 2),
        },
    }


def process_sheet_bytes(
    content: bytes,
    filename: str,
    pipeline: OCRv2Pipeline,
    extract_total_marks: bool = True,
    extract_question_marks: bool = False,
    phase: Optional[str] = "full",
    enable_m7_rules: Optional[bool] = None,
    enable_page_localiser: Optional[bool] = None,
    subject_code_declared: Optional[str] = None,
) -> Dict[str, Any]:
    """Processes raw image bytes through full OCR v2 pipeline and returns structured result."""
    # 1. Validation
    if len(content) > settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds maximum allowed size of {settings.MAX_UPLOAD_SIZE_MB}MB.",
        )
    if len(content) < 100:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file payload is empty or corrupted.",
        )

    # 2. Decode
    t0 = time.perf_counter()
    img = pipeline.normaliser.decode(content)
    if img is None or img.size == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file could not be decoded as a valid image. Ensure image is not corrupted.",
        )
    t_decode = (time.perf_counter() - t0) * 1000.0

    # 2b. Page localisation & boundary validation (OFF by default unless configured or requested)
    use_localiser = settings.ENABLE_PAGE_LOCALISER if enable_page_localiser is None else enable_page_localiser
    if use_localiser:
        t0_loc = time.perf_counter()
        loc_res = pipeline.localiser.localise(img)
        t_loc = (time.perf_counter() - t0_loc) * 1000.0
        page_status_val = loc_res.page_status
        page_conf_val = round(float(loc_res.page_confidence), 4)
        page_quad_val = loc_res.page_quad.tolist() if loc_res.page_quad is not None else None
    else:
        t_loc = 0.0
        loc_res = None
        page_status_val = "NOT_RUN"
        page_conf_val = None
        page_quad_val = None

    if loc_res is not None and loc_res.page_status in ("CUT_OFF", "NOT_FOUND"):
        all_raw_reasons = ["PAGE_CUT_OFF_OR_UNRECOGNISED"]
        rescan_rec, needs_rev, all_clean = classify_flags(all_raw_reasons)
        resp_dict = {
            "filename": filename,
            "format_id": "UNKNOWN",
            "detected_format": "UNKNOWN",
            "layout_confidence": 0.0,
            "page_status": page_status_val,
            "page_confidence": page_conf_val,
            "page_quad": page_quad_val,
            "rescan_recommended": True,
            "needs_review": True,
            "review_reasons": all_clean,
            "overall_needs_review": True,
            "enrolment": {
                "value": None,
                "raw_text": "",
                "confidence": 0.0,
                "char_confidences": [],
                "needs_review": True,
                "rescan_recommended": True,
                "review_reasons": ["PAGE_CUT_OFF_OR_UNRECOGNISED"],
            },
            "subject_code": {
                "value": None,
                "raw_text": "",
                "confidence": 0.0,
                "matched_code": None,
                "needs_review": True,
                "rescan_recommended": True,
                "review_reasons": ["PAGE_CUT_OFF_OR_UNRECOGNISED"],
            },
            "total_marks": {
                "value": None,
                "raw_text": "",
                "confidence": 0.0,
                "flags": ["PAGE_CUT_OFF_OR_UNRECOGNISED"],
            } if extract_total_marks else {"status": "SKIPPED"},
            "alignment": {
                "dx": 0.0,
                "dy": 0.0,
                "rot_deg": round(float(loc_res.estimated_rotation), 3),
                "quality_score": 0.0,
                "needs_review": True,
                "rescan_recommended": True,
                "review_reasons": ["PAGE_CUT_OFF_OR_UNRECOGNISED"],
            },
            "latency_ms": {
                "decode": round(t_decode, 2),
                "page_localise": round(t_loc, 2),
                "format_detect": 0.0,
                "normalise": 0.0,
                "crop": 0.0,
                "read": 0.0,
                "total": round(t_decode + t_loc, 2),
            },
        }
        if extract_question_marks:
            resp_dict["q_marks"] = [
                {
                    "q": j + 1,
                    "value": None,
                    "raw_text": "",
                    "confidence": 0.0,
                    "flags": ["PAGE_CUT_OFF_OR_UNRECOGNISED"],
                }
                for j in range(5)
            ]
            resp_dict["marks_sum"] = {
                "status": "UNAVAILABLE",
                "sum": None,
                "total": None,
                "difference": None,
            }
        return resp_dict

    if loc_res is not None and loc_res.normalised_image is not None:
        img = loc_res.normalised_image

    # 3. Single Canonical 1600w Resize + Lightweight Pre-Gate (<1 ms)
    t1 = time.perf_counter()
    can_bgr, _ = pipeline.normaliser.resize_to_canonical_width(img)
    can_gray = cv2.cvtColor(can_bgr, cv2.COLOR_BGR2GRAY) if can_bgr.ndim == 3 else can_bgr
    canvas_ok, _, canvas_reasons, _ = pipeline.normaliser.validate_canvas(img, can_gray=can_gray)
    format_id = "format_original"
    fmt_cfg = pipeline.configs.get(format_id)
    t_fmt = (time.perf_counter() - t1) * 1000.0

    if not canvas_ok or fmt_cfg is None:
        all_raw_reasons = ["UNKNOWN_FORMAT"] + canvas_reasons
        rescan_rec, needs_rev, all_clean = classify_flags(all_raw_reasons)
        field_reasons = ["UNKNOWN_FORMAT"]
        if any("INVALID_ASPECT_RATIO" in r for r in canvas_reasons):
            rescan_rec = True
            if "PARTIAL_SHEET" not in all_clean:
                all_clean.append("PARTIAL_SHEET")
            field_reasons.append("PARTIAL_SHEET")
        return _build_unrecognised_sheet_response(
            filename=filename,
            page_status_val=page_status_val,
            page_conf_val=page_conf_val,
            page_quad_val=page_quad_val,
            layout_confidence=0.0,
            rescan_rec=rescan_rec,
            needs_rev=needs_rev,
            reasons_clean=all_clean,
            field_reasons=field_reasons,
            extract_total_marks=extract_total_marks,
            t_decode=t_decode,
            t_loc=t_loc,
            t_fmt=t_fmt,
        )

    use_m7 = (
        bool(fmt_cfg.get("m7_rules_enabled", True))
        if (enable_m7_rules is None and fmt_cfg is not None)
        else (True if enable_m7_rules is None else bool(enable_m7_rules))
    )

    # 4. Single-pass Orientation Check, Comb Detection, Cover Gate & Deskew Alignment
    t2 = time.perf_counter()
    align_res = pipeline.normaliser.align_page(
        img,
        format_id=format_id,
        format_config=fmt_cfg,
        align_mode="comb_center",
        pre_can=can_bgr,
        pre_can_gray=can_gray,
        enforce_cover_gate=True,
    )
    t_align = (time.perf_counter() - t2) * 1000.0

    if not align_res.is_valid_cover:
        all_raw_reasons = ["UNKNOWN_FORMAT"] + list(align_res.review_reasons or [])
        _, _, all_clean = classify_flags(all_raw_reasons)
        return _build_unrecognised_sheet_response(
            filename=filename,
            page_status_val=page_status_val,
            page_conf_val=page_conf_val,
            page_quad_val=page_quad_val,
            layout_confidence=align_res.quality_score,
            rescan_rec=True,
            needs_rev=True,
            reasons_clean=all_clean,
            field_reasons=["UNKNOWN_FORMAT"],
            extract_total_marks=extract_total_marks,
            t_decode=t_decode,
            t_loc=t_loc,
            t_fmt=t_fmt,
            t_align=t_align,
        )

    work_can = align_res.image if (align_res.image is not None and align_res.image.size > 0) else can_bgr
    gt_can = getattr(align_res, "oriented_canonical", None)
    if gt_can is None or gt_can.size == 0:
        gt_can = can_bgr

    # 5. Field cropping (single oriented, aligned canvas)
    t3 = time.perf_counter()
    crops = pipeline.cropper.crop_fields(
        work_can,
        format_id=format_id,
        format_config=fmt_cfg,
        comb_box=align_res.comb_box,
        alignment_score=align_res.quality_score,
    )
    e_crop_res = crops.get("enrollment_no")
    s_crop_res = crops.get("subject_code")
    e_crop = e_crop_res.crop if e_crop_res else None
    s_crop = s_crop_res.crop if s_crop_res else None
    e_status = e_crop_res.status if e_crop_res else "MISSING"

    sc_l = None
    if use_m7 and fmt_cfg and "subject_code" in fmt_cfg.get("fields", {}):
        sc_l, _, _, _ = crop_subject_code_single_line(
            work_can, format_id, comb_box=align_res.comb_box, cfg=fmt_cfg
        )

    gt_crop = None
    match_score = 1.0
    tm_norm_box = None
    gt_clipped = False
    if extract_total_marks:
        if use_m7:
            gt_crop, match_score, (gx1, gy1, gx2, gy2) = extract_total_crop_m7(
                gt_can, format_id, tmpl_a=pipeline.cropper.tmpl_a, cfg=fmt_cfg
            )
            gt_box_src = gt_can
            if (gt_crop is None or match_score < 0.50) and work_can is not gt_can:
                wc_crop, wc_score, wc_box = extract_total_crop_m7(
                    work_can, format_id, tmpl_a=pipeline.cropper.tmpl_a, cfg=fmt_cfg
                )
                if wc_crop is not None and (gt_crop is None or wc_score > match_score):
                    gt_crop, match_score, (gx1, gy1, gx2, gy2) = wc_crop, wc_score, wc_box
                    gt_box_src = work_can
            tm_norm_box = _norm_box(gx1, gy1, gx2, gy2, gt_box_src.shape[1], gt_box_src.shape[0])
            edge_crop = gt_box_src[gy1:gy2, gx1:gt_box_src.shape[1]] if (gt_crop is not None and gy2 > gy1) else gt_crop
            gt_clipped = check_total_clipped(edge_crop, touched_page_edge=(gx2 >= int(0.99 * gt_box_src.shape[1])), cfg=fmt_cfg)
        else:
            gt_crop_res = crops.get("grand_total")
            gt_crop = gt_crop_res.crop if gt_crop_res else None
            if gt_crop_res and gt_crop_res.roi_fraction:
                tm_norm_box = [round(float(v), 4) for v in gt_crop_res.roi_fraction]
    t_crop = (time.perf_counter() - t3) * 1000.0

    # 6. Consolidated Pass 1: single batched ONNX call across all header fields
    t4 = time.perf_counter()
    hdr_res = pipeline.reader.read_header_batch(
        enrol_crop=e_crop,
        enrol_crop_status=e_status,
        subj_crop=s_crop,
        subj_m7_crop=sc_l,
        format_config=fmt_cfg,
        gt_crop=gt_crop,
        gt_clipped=gt_clipped,
        extract_total_marks=extract_total_marks,
        use_m7=use_m7,
    )
    t_read = (time.perf_counter() - t4) * 1000.0

    e_res = hdr_res["enrollment_no"]
    s_res = hdr_res["subject_code"]
    s_m7_res = hdr_res["subject_m7"]
    tm_res = hdr_res["total_marks"]

    e_raw_reasons = e_res.review_reasons if e_res else ["MISSING_ENROLMENT_FIELD"]
    s_raw_reasons = s_res.review_reasons if s_res else ["MISSING_SUBJECT_CODE_FIELD"]
    if s_m7_res is not None and s_m7_res.get("shape_valid"):
        s_raw_reasons = list(s_m7_res.get("flags", []))
    a_raw_reasons = align_res.review_reasons

    # Propagate tilt skew flags to enrolment and total marks so tilted reads are never unflagged
    has_skew = any("SKEW" in r for r in a_raw_reasons)
    if has_skew:
        skew_flag = next((r for r in a_raw_reasons if "SKEW" in r), "EXCESSIVE_SKEW")
        if skew_flag not in e_raw_reasons:
            e_raw_reasons.append(skew_flag)

    a_rescan, a_review, a_clean = classify_flags(a_raw_reasons)
    e_rescan, e_review, e_clean = classify_flags(e_raw_reasons)
    s_rescan, s_review, s_clean = classify_flags(s_raw_reasons)

    if extract_total_marks and tm_res is not None:
        if use_m7 and (gt_crop is None or match_score < 0.40):
            if "LOW_TEMPLATE_CONFIDENCE" not in tm_res.get("flags", []):
                tm_res.setdefault("flags", []).append("LOW_TEMPLATE_CONFIDENCE")
        if has_skew:
            if "EXCESSIVE_SKEW" not in tm_res.get("flags", []):
                tm_res.setdefault("flags", []).append("EXCESSIVE_SKEW")

    # 8. Consolidated Pass 2: Question marks extraction (<= 1 ONNX batch)
    q_marks_list = None
    marks_sum_dict = None
    q_norm_boxes: Dict[str, List[float]] = {}
    q_meta_cached: Optional[Dict[str, Any]] = None
    t_qmarks = 0.0
    if extract_question_marks and phase in ("full", "phase2") and fmt_cfg and "question_marks" in fmt_cfg.get("fields", {}):
        t_q0 = time.perf_counter()
        q_crops, q_bboxes, q_meta = pipeline.table_detector.extract_table_cells(work_can, format_id, fmt_cfg)
        q_meta_cached = q_meta
        c_can_h, c_can_w = work_can.shape[:2]
        if len(q_bboxes) == 5:
            for bj, box in enumerate(q_bboxes):
                nb = _norm_box(box[0], box[1], box[2], box[3], c_can_w, c_can_h)
                if nb:
                    q_norm_boxes[f"q{bj + 1}"] = nb

        q_vals = []
        q_flags_list = []
        q_marks_list = []

        if q_meta.get("status") == "OK" and len(q_crops) == 5:
            max_m = fmt_cfg["fields"]["question_marks"].get("max_marks_per_question", 14.0)
            m7_c_cfg = fmt_cfg["fields"]["question_marks"].get("m7_cell_rules", {})
            bw = m7_c_cfg.get("min_batch_width", 256) if use_m7 else 320
            crossed_flags = [False] * 5
            vis_det_flags = [False] * 5
            batch_q_crops: List[np.ndarray] = []
            batch_q_indices: List[int] = []

            for j in range(5):
                crop_j = q_crops[j]
                if use_m7 and detect_crossed_out_cell(crop_j, cfg=m7_c_cfg):
                    crossed_flags[j] = True
                    continue
                # Remove border lines BEFORE visual stacked-fraction detection so table borders never trigger false chops
                rec_c = (
                    apply_crop_remedy(crop_j, pad_pct=float(m7_c_cfg.get("crop_pad_pct", 0.0)), remove_border=True)
                    if (use_m7 and m7_c_cfg.get("remove_border", False))
                    else crop_j
                )
                if use_m7 and m7_c_cfg.get("enable_visual_stacked_fraction", True):
                    v_det, s_crop = detect_visual_stacked_fraction(rec_c, cfg=m7_c_cfg)
                    if v_det:
                        vis_det_flags[j] = True
                        rec_c = s_crop
                if rec_c.ndim == 3:
                    rec_c = cv2.cvtColor(cv2.cvtColor(rec_c, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
                batch_q_crops.append(rec_c)
                batch_q_indices.append(j)

            q_out = None
            q_preds_map: Dict[int, tuple] = {}
            q_out_idx_map: Dict[int, int] = {}
            if batch_q_crops:
                q_inp = pipeline.cell_reader.preprocess_crops(batch_q_crops, min_batch_width=bw)
                q_out = pipeline.ort_session.run(None, {"x": q_inp})[0]
                decoded_q = pipeline.cell_reader.decode_predictions(q_out)
                for b_idx, j_orig in enumerate(batch_q_indices):
                    q_preds_map[j_orig] = decoded_q[b_idx]
                    q_out_idx_map[j_orig] = b_idx

            for j in range(5):
                if crossed_flags[j]:
                    raw_text, conf = "", 1.0
                    val, c_conf, flags = None, conf, ["CROSSED_OUT"]
                else:
                    raw_text, conf = q_preds_map.get(j, ("", 0.0))
                    crop_j = q_crops[j]
                    if use_m7:
                        val, c_conf, flags, _ = parse_question_cell_m7(
                            raw_text, conf, max_marks=max_m, mode="grammar_and_overmax", visual_fraction_detected=vis_det_flags[j]
                        )
                        if m7_c_cfg.get("enable_unreadable_signals", True) and q_out is not None and j in q_out_idx_map:
                            marg = compute_ctc_top2_margin(q_out[q_out_idx_map[j]])
                            sigs = check_unreadable_signals(crop_j, val, flags, conf, px_val=val, top2_margin=marg, cfg=m7_c_cfg)
                            if sigs["combined_flag"] and "UNCERTAIN_READ" not in flags:
                                flags.append("UNCERTAIN_READ")
                    else:
                        val, c_conf, flags = parse_question_cell(raw_text, conf, max_marks=max_m)
                q_vals.append(val)
                q_flags_list.append(flags)
                q_marks_list.append({
                    "q": j + 1,
                    "value": val,
                    "raw_text": raw_text,
                    "confidence": round(float(c_conf), 4),
                    "flags": flags
                })
        elif q_meta.get("status") == "POOR_GRID_ALIGNMENT":
            for j in range(5):
                q_marks_list.append({
                    "q": j + 1,
                    "value": None,
                    "raw_text": "",
                    "confidence": 0.0,
                    "flags": ["POOR_GRID_ALIGNMENT"]
                })
            q_vals = [None] * 5
            q_flags_list = [["POOR_GRID_ALIGNMENT"]] * 5
        else:
            for j in range(5):
                q_marks_list.append({
                    "q": j + 1,
                    "value": None,
                    "raw_text": "",
                    "confidence": 0.0,
                    "flags": ["TABLE_DETECTION_FAILED", q_meta.get("reason", "UNAVAILABLE")]
                })
            q_vals = [None] * 5
            q_flags_list = [["TABLE_DETECTION_FAILED"]] * 5
            
        tot_v = tm_res.get("value") if tm_res else None
        tot_flags = tm_res.get("flags", []) if tm_res else []
        st, s_q, t_v, diff = compute_sum_status(q_vals, q_flags_list, tot_v, tot_flags)
        if use_m7:
            max_m_q = fmt_cfg["fields"]["question_marks"].get("max_marks_per_question", 14.0)
            q_sugs = compute_q_cell_suggestions(q_vals, q_flags_list, tot_v, tot_flags, max_marks=max_m_q)
            if q_sugs is not None:
                sug_idx, sug_cands = q_sugs
                q_marks_list[sug_idx]["suggestions"] = sug_cands
                q_marks_list[sug_idx]["suggestion"] = sug_cands[0]
                if "SUGGESTED_FROM_SUM" not in q_marks_list[sug_idx]["flags"]:
                    q_marks_list[sug_idx]["flags"].append("SUGGESTED_FROM_SUM")
                st = "UNAVAILABLE"

            tot_sug = compute_total_suggestion_from_cells(q_vals, q_flags_list, tot_v, tot_flags)
            if tot_sug is not None:
                if tm_res is None:
                    tm_res = {"value": None, "raw_text": "", "confidence": 0.0, "flags": ["SUGGESTED_FROM_CELLS"]}
                else:
                    if "SUGGESTED_FROM_CELLS" not in tm_res.get("flags", []):
                        tm_res.setdefault("flags", []).append("SUGGESTED_FROM_CELLS")
                tm_res["suggestion"] = tot_sug
                if tm_res.get("value") is None:
                    # Decision DEPLOY-2c: A total derived from cells is a suggestion, NEVER the value.
                    # grand_total.value holds only a value read from the grand-total field.
                    # When it is null and the cells are readable, put the derived number in suggestion,
                    # set needs_review = true, keep sum status UNAVAILABLE (never AGREE).
                    for rec_flg in (
                        "RECOVERED_FROM_CELL_CONSENSUS",
                        "TOTAL_DERIVED_FROM_CELLS",
                        "SUM_GATE_CIRCULAR_PREVENTED",
                        "needs_review",
                    ):
                        if rec_flg not in tm_res.get("flags", []):
                            tm_res.setdefault("flags", []).append(rec_flg)
            if tm_res and any(
                f in tm_res.get("flags", [])
                for f in (
                    "RECOVERED_FROM_CELL_CONSENSUS",
                    "SUGGESTED_FROM_CELLS",
                    "TOTAL_DERIVED_FROM_CELLS",
                    "SUM_GATE_CIRCULAR_PREVENTED",
                )
            ):
                if st == "AGREE":
                    st = "UNAVAILABLE"
                if "SUM_GATE_CIRCULAR_PREVENTED" not in tm_res.get("flags", []):
                    tm_res.setdefault("flags", []).append("SUM_GATE_CIRCULAR_PREVENTED")
        marks_sum_dict = {
            "status": "UNAVAILABLE"
            if (
                tm_res
                and any(
                    f in tm_res.get("flags", [])
                    for f in (
                        "RECOVERED_FROM_CELL_CONSENSUS",
                        "SUGGESTED_FROM_CELLS",
                        "TOTAL_DERIVED_FROM_CELLS",
                        "SUM_GATE_CIRCULAR_PREVENTED",
                    )
                )
            )
            else st,
            "sum": round(float(s_q), 2) if s_q is not None else None,
            "total": round(float(t_v), 2) if t_v is not None else None,
            "difference": round(float(diff), 2) if diff is not None else None,
        }
        t_qmarks = (time.perf_counter() - t_q0) * 1000.0

    all_raw_reasons = a_raw_reasons + e_raw_reasons + s_raw_reasons
    if tm_res and ("needs_review" in tm_res.get("flags", [])):
        all_raw_reasons.append(f"TOTAL_MARKS_REVIEW_{','.join(tm_res.get('flags', []))}")
    if marks_sum_dict and marks_sum_dict.get("status") in ("MISMATCH", "POSSIBLE_GRACE"):
        all_raw_reasons.append(f"MARKS_SUM_{marks_sum_dict.get('status')}")
    if q_marks_list:
        _q_review_triggers = {
            "needs_review",
            "UNCERTAIN_READ",
            "NON_HALF_MULTIPLE",
            "OUT_OF_RANGE",
            "NON_NUMERIC",
            "PARSE_FAILED",
            "UNREADABLE",
            "POOR_GRID_ALIGNMENT",
            "TABLE_DETECTION_FAILED",
            "SUGGESTED_FROM_SUM",
            "INCOMPLETE_EXPRESSION",
        }
        for qm in q_marks_list:
            q_flgs = [f for f in qm.get("flags", []) if f in _q_review_triggers]
            if q_flgs:
                if "POOR_GRID_ALIGNMENT" in q_flgs:
                    all_raw_reasons.append("POOR_GRID_ALIGNMENT")
                elif "OUT_OF_RANGE" in q_flgs:
                    all_raw_reasons.append("OUT_OF_RANGE")
                elif "NON_HALF_MULTIPLE" in q_flgs:
                    all_raw_reasons.append("NON_HALF_MULTIPLE")
                else:
                    all_raw_reasons.append(f"Q_MARKS_REVIEW_Q{qm.get('q')}")
    rescan_rec, needs_rev, all_clean = classify_flags(all_raw_reasons)

    t_total = t_decode + t_loc + t_fmt + t_align + t_crop + t_read + t_qmarks

    if s_m7_res is not None and s_m7_res.get("shape_valid") and s_m7_res.get("value") is not None:
        known_codes = fmt_cfg.get("fields", {}).get("subject_code", {}).get("known_codes", []) if fmt_cfg else []
        s_m7_val = s_m7_res["value"]
        s_res_match = s_res.metadata.get("matched_code") if s_res else None
        s_matched = s_m7_val if s_m7_val in known_codes else s_res_match
        s_final_val = s_matched if s_matched else s_m7_val
        s_raw_txt = s_m7_res.get("raw_text", "")
        s_conf_val = round(float(s_m7_res.get("confidence", 0.0)), 4)
    else:
        s_matched = s_res.metadata.get("matched_code") if s_res else None
        s_final_val = s_matched if s_matched else (s_res.parsed_value if s_res else None)
        s_raw_txt = s_res.raw_text if s_res else ""
        s_conf_val = round(s_res.confidence, 4) if s_res else 0.0

    layout_conf = max(
        float(align_res.quality_score),
        0.72 if getattr(align_res, "comb_v_bars", 0) >= 10 else float(align_res.quality_score),
    )

    resp_dict = {
        "filename": filename,
        "format_id": format_id,
        "detected_format": format_id,
        "layout_confidence": round(min(1.0, layout_conf), 4),
        "page_status": page_status_val,
        "page_confidence": page_conf_val,
        "page_quad": page_quad_val,
        "rescan_recommended": rescan_rec,
        "needs_review": needs_rev,
        "review_reasons": all_clean,
        "overall_needs_review": needs_rev,
        "enrolment": {
            "value": e_res.parsed_value if e_res else None,
            "raw_text": e_res.raw_text if e_res else "",
            "confidence": round(e_res.confidence, 4) if e_res else 0.0,
            "char_confidences": [round(c, 4) for c in e_res.metadata.get("char_confidences", [])] if e_res else [],
            "needs_review": e_review,
            "rescan_recommended": e_rescan,
            "review_reasons": e_clean,
        },
        "subject_code": {
            "value": s_final_val,
            "raw_text": s_raw_txt,
            "confidence": s_conf_val,
            "matched_code": s_matched,
            "needs_review": s_review,
            "rescan_recommended": s_rescan,
            "review_reasons": s_clean,
        },
        "total_marks": {
            "value": tm_res["value"],
            "raw_text": tm_res["raw_text"],
            "confidence": tm_res["confidence"],
            "flags": tm_res["flags"],
        } if tm_res is not None else {
            "status": "SKIPPED"
        },
        "alignment": {
            "dx": round(align_res.transform.dx, 2),
            "dy": round(align_res.transform.dy, 2),
            "rot_deg": round(align_res.transform.rot_deg, 3),
            "quality_score": round(align_res.quality_score, 4),
            "needs_review": a_review,
            "rescan_recommended": a_rescan,
            "review_reasons": a_clean,
        },
        "latency_ms": {
            "decode": round(t_decode, 2),
            "page_localise": round(t_loc, 2),
            "format_detect": round(t_fmt, 2),
            "normalise": round(t_align, 2),
            "crop": round(t_crop, 2),
            "read": round(t_read, 2),
            "total": round(t_total, 2),
        },
    }
    if use_m7 and tm_res is not None and "suggestion" in tm_res:
        resp_dict["total_marks"]["suggestion"] = tm_res["suggestion"]
    if extract_question_marks and q_marks_list is not None:
        resp_dict["q_marks"] = q_marks_list
        resp_dict["question_marks"] = q_marks_list
        resp_dict["marks_sum"] = marks_sum_dict
        resp_dict["latency_ms"]["question_marks"] = round(t_qmarks, 2)

    # -------------------------------------------------------------------------
    # PARTIAL SHEET DETECTION (DEPLOY-1 CRITERION 3)
    # Detect if enrolment comb, marks table, or grand-total anchor is missing.
    # -------------------------------------------------------------------------
    comb_missing = (
        (align_res.comb_box is None)
        or (e_crop is None)
        or (e_status in ("MISSING", "FAILED"))
        or any(r.endswith("COMB_NOT_FOUND") or r.endswith("COMB_DETECTION_FAILED") for r in align_res.review_reasons)
        or (any("COMB_NOT_FULLY_DETECTED" in r for r in align_res.review_reasons) and not (e_res and e_res.parsed_value))
    )
    gt_missing = (tm_res is not None and "ANCHOR_NOT_FOUND" in tm_res.get("flags", [])) or (extract_total_marks and (gt_crop is None or match_score < 0.35))

    tbl_missing = False
    if fmt_cfg and "question_marks" in fmt_cfg.get("fields", {}):
        q_meta_chk = q_meta_cached
        if q_meta_chk is None:
            _, _, q_meta_chk = pipeline.table_detector.extract_table_cells(work_can, format_id, fmt_cfg)
        if q_meta_chk.get("status") in ("UNAVAILABLE", "TABLE_NOT_FOUND", "MISSING") and q_meta_chk.get("reason") in ("HDR_ANCHOR_NOT_FOUND", "GT_ANCHOR_NOT_FOUND", "INSUFFICIENT_LINES"):
            tbl_missing = True

    is_partial = comb_missing or gt_missing or tbl_missing
    if is_partial:
        resp_dict["rescan_recommended"] = True
        resp_dict["needs_review"] = True
        resp_dict["overall_needs_review"] = True
        if "PARTIAL_SHEET" not in resp_dict["review_reasons"]:
            resp_dict["review_reasons"].append("PARTIAL_SHEET")

        if "enrolment" in resp_dict and isinstance(resp_dict["enrolment"], dict):
            if "PARTIAL_SHEET" not in resp_dict["enrolment"]["review_reasons"]:
                resp_dict["enrolment"]["review_reasons"].append("PARTIAL_SHEET")
            resp_dict["enrolment"]["rescan_recommended"] = True
            resp_dict["enrolment"]["needs_review"] = True

        if "subject_code" in resp_dict and isinstance(resp_dict["subject_code"], dict):
            if "PARTIAL_SHEET" not in resp_dict["subject_code"]["review_reasons"]:
                resp_dict["subject_code"]["review_reasons"].append("PARTIAL_SHEET")
            resp_dict["subject_code"]["rescan_recommended"] = True
            resp_dict["subject_code"]["needs_review"] = True

        if "total_marks" in resp_dict and isinstance(resp_dict["total_marks"], dict):
            if "flags" in resp_dict["total_marks"]:
                if "PARTIAL_SHEET" not in resp_dict["total_marks"]["flags"]:
                    resp_dict["total_marks"]["flags"].append("PARTIAL_SHEET")
            resp_dict["total_marks"]["rescan_recommended"] = True
            resp_dict["total_marks"]["needs_review"] = True

        if "q_marks" in resp_dict and isinstance(resp_dict["q_marks"], list):
            for qm in resp_dict["q_marks"]:
                if isinstance(qm, dict) and "flags" in qm:
                    if "PARTIAL_SHEET" not in qm["flags"]:
                        qm["flags"].append("PARTIAL_SHEET")

    # -------------------------------------------------------------------------
    # DECLARED SUBJECT CODE (DEPLOY-1 CRITERION 4)
    # -------------------------------------------------------------------------
    if subject_code_declared is not None and str(subject_code_declared).strip():
        decl = str(subject_code_declared).strip()
        ocr_val = resp_dict["subject_code"]["value"]
        resp_dict["subject_code"]["value"] = decl
        resp_dict["subject_code"]["source"] = "declared"
        resp_dict["subject_code"]["subject_code_read"] = ocr_val
    else:
        resp_dict["subject_code"]["source"] = "ocr"

    field_boxes: Dict[str, List[float]] = {}
    if e_crop_res and e_crop_res.roi_fraction:
        field_boxes["enrolment"] = [round(float(v), 4) for v in e_crop_res.roi_fraction]
    if s_crop_res and s_crop_res.roi_fraction:
        field_boxes["subject_code"] = [round(float(v), 4) for v in s_crop_res.roi_fraction]
    if tm_norm_box:
        field_boxes["total_marks"] = tm_norm_box
    field_boxes.update(q_norm_boxes)
    if field_boxes:
        resp_dict["field_boxes"] = field_boxes

    # -------------------------------------------------------------------------
    # DESKEWED WEB PREVIEW FOR BROWSER INSPECTOR (Ultra-compressed ~140KB JPEG)
    # -------------------------------------------------------------------------
    if align_res is not None and align_res.image is not None and align_res.image.size > 0:
        prev_h, prev_w = align_res.image.shape[:2]
        if prev_w > 1000:
            scale = 1000.0 / prev_w
            prev_mat = cv2.resize(align_res.image, (1000, int(prev_h * scale)), interpolation=cv2.INTER_AREA)
        else:
            prev_mat = align_res.image
        success, buf = cv2.imencode(".jpg", prev_mat, [cv2.IMWRITE_JPEG_QUALITY, 68])
        if success:
            resp_dict["image_preview"] = f"data:image/jpeg;base64,{base64.b64encode(buf).decode('ascii')}"

    _maybe_trim_memory()

    return resp_dict


def _log_predict_received(filename: str, size_kb: float, content_type: Optional[str], current_key: KeyInfo) -> None:
    recv_log = (
        f"\n{'='*60}\n"
        f">>> [PREDICT RECEIVED] File: {filename} | Size: {size_kb:.2f} KB | ContentType: {content_type}\n"
        f"    Caller Key: {current_key.key_id} ({current_key.name})\n"
        f"{'='*60}"
    )
    logger.info(recv_log)
    print(recv_log, flush=True)


def _log_predict_complete(filename: str, elapsed_ms: float, result: Dict[str, Any]) -> None:
    enrolment = result.get("enrolment", {}).get("value") if isinstance(result.get("enrolment"), dict) else None
    conf = result.get("enrolment", {}).get("confidence") if isinstance(result.get("enrolment"), dict) else None
    total = result.get("total_marks", {}).get("value") if isinstance(result.get("total_marks"), dict) else None
    sum_info = result.get("marks_sum", {})
    sum_status = sum_info.get("status") if isinstance(sum_info, dict) else None
    q_marks = result.get("q_marks", [])
    q_summary = [f"Q{q.get('q')}: {q.get('value')}" for q in q_marks if isinstance(q, dict)] if q_marks else []

    complete_log = (
        f"\n{'='*60}\n"
        f"<<< [PREDICT COMPLETE] File: {filename} in {elapsed_ms:.2f} ms\n"
        f"    [OUTPUT GENERATED]:\n"
        f"    * Enrolment: {enrolment} (confidence: {conf})\n"
        f"    * Total Marks: {total}\n"
        f"    * Sum Agreement Status: {sum_status}\n"
        f"    * Question Marks: {q_summary}\n"
        f"    * Needs Review: {result.get('needs_review')} (Reasons: {result.get('review_reasons')})\n"
        f"    * Rescan Recommended: {result.get('rescan_recommended')}\n"
        f"{'='*60}"
    )
    logger.info(complete_log)
    print(complete_log, flush=True)


async def _run_predict_bytes_async(
    content: bytes,
    filename: str,
    pipeline: OCRv2Pipeline,
    content_type: Optional[str],
    current_key: KeyInfo,
    extract_total_marks: bool,
    extract_question_marks: bool,
    phase: Optional[str],
    enable_m7_rules: Optional[bool],
    enable_page_localiser: Optional[bool],
    subject_code_declared: Optional[str],
) -> Dict[str, Any]:
    _log_predict_received(filename, len(content) / 1024.0, content_type, current_key)
    t0 = time.time()
    try:
        result = await run_in_threadpool(
            process_sheet_bytes,
            content,
            filename,
            pipeline,
            extract_total_marks=extract_total_marks,
            extract_question_marks=extract_question_marks,
            phase=phase,
            enable_m7_rules=enable_m7_rules,
            enable_page_localiser=enable_page_localiser,
            subject_code_declared=subject_code_declared,
        )
    except Exception as exc:
        err_log = f"\n{'='*60}\n!!! [PREDICT ERROR] for {filename}: {exc}\n{'='*60}"
        logger.error(err_log, exc_info=True)
        print(err_log, flush=True)
        raise exc
    _log_predict_complete(filename, (time.time() - t0) * 1000.0, result)
    return result



@router.post("/predict")
async def predict_v2(
    request: Request,
    file: UploadFile = File(...),
    subject_code_declared: Optional[str] = Form(None),
    extract_total_marks: bool = Form(True),
    extract_question_marks: bool = Form(False),
    phase: Optional[str] = Form("full"),
    enable_m7_rules: Optional[bool] = Form(None),
    enable_page_localiser: Optional[bool] = Form(None),
    current_key: KeyInfo = Depends(get_current_key),
):
    """Single-sheet OCR v2 prediction endpoint."""
    if not extract_question_marks and request.query_params.get("extract_question_marks", "").lower() in ("true", "1"):
        extract_question_marks = True
    rate_limiter.check_rate_limit(current_key.key_id, current_key.rate_limit_rpm)
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file format '{ext}'. Allowed extensions: {', '.join(sorted(ALLOWED_EXTENSIONS))}",
        )

    pipeline = get_pipeline()
    content = await file.read()
    return await _run_predict_bytes_async(
        content=content,
        filename=file.filename or "unknown",
        pipeline=pipeline,
        content_type=file.content_type,
        current_key=current_key,
        extract_total_marks=extract_total_marks,
        extract_question_marks=extract_question_marks,
        phase=phase,
        enable_m7_rules=enable_m7_rules,
        enable_page_localiser=enable_page_localiser,
        subject_code_declared=subject_code_declared,
    )


@router.post("/batch")
async def batch_v2(
    request: Request,
    files: List[UploadFile] = File(...),
    subject_code_declared: Optional[str] = Form(None),
    roster: Optional[str] = Form(None),
    extract_total_marks: bool = Form(True),
    extract_question_marks: bool = Form(False),
    phase: Optional[str] = Form("full"),
    enable_m7_rules: Optional[bool] = Form(None),
    enable_page_localiser: Optional[bool] = Form(None),
    current_key: KeyInfo = Depends(get_current_key),
):
    """Batch OCR v2 prediction endpoint with bundle-level subject_code consensus and batch review signals."""
    if not extract_question_marks and request.query_params.get("extract_question_marks", "").lower() in ("true", "1"):
        extract_question_marks = True
    rate_limiter.check_rate_limit(current_key.key_id, current_key.rate_limit_rpm)
    if not files:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No files provided for batch processing.",
        )

    pipeline = get_pipeline()
    results = []
    sheet_records = []

    for file in files:
        ext = Path(file.filename or "").suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"File '{file.filename}' has unsupported format '{ext}'.",
            )
        content = await file.read()
        sheet_res = await run_in_threadpool(
            process_sheet_bytes,
            content,
            file.filename or "unknown",
            pipeline,
            extract_total_marks=extract_total_marks,
            extract_question_marks=extract_question_marks,
            phase=phase,
            enable_m7_rules=enable_m7_rules,
            enable_page_localiser=enable_page_localiser,
            subject_code_declared=subject_code_declared,
        )
        results.append(sheet_res)


        read_code = sheet_res["subject_code"].get("subject_code_read") or sheet_res["subject_code"].get("matched_code") or sheet_res["subject_code"].get("value")
        sheet_records.append({
            "sheet_name": file.filename or f"sheet_{len(sheet_records)}",
            "matched_code": read_code,
            "fields": {
                "subject_code": {
                    "parsed_value": read_code,
                    "matched_code": sheet_res["subject_code"].get("matched_code"),
                    "raw_text": sheet_res["subject_code"]["raw_text"],
                    "confidence": sheet_res["subject_code"]["confidence"],
                }
            }
        })

    # Consensus calculation
    vote_res = pipeline.consensus.compute_consensus(
        sheet_records=sheet_records,
        subject_code_declared=subject_code_declared,
    )

    # Optional roster parsing
    parsed_roster = None
    if roster:
        try:
            import json
            val = json.loads(roster)
            if isinstance(val, list):
                parsed_roster = [str(x).strip() for x in val]
            else:
                parsed_roster = [str(roster).strip()]
        except Exception:
            parsed_roster = [x.strip() for x in roster.split(",") if x.strip()]

    # Batch review evaluation
    review_res = pipeline.review_manager.evaluate_batch(
        sheets=results,
        roster=parsed_roster,
    )

    return {
        "total_sheets": len(results),
        "sheets": review_res.sheets,
        "batch_consensus": asdict(vote_res),
        "batch_review": {
            "total_sheets": review_res.total_sheets,
            "flagged_sheets": review_res.flagged_sheets,
            "rescan_count": review_res.rescan_count,
            "duplicate_enrolments": review_res.duplicate_enrolments,
            "roster_provided": review_res.roster_provided,
            "missing_from_batch": review_res.missing_from_batch,
        },
    }


_PDF_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_PDF_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}\.jpg$")


def _get_pdf_sessions_dir() -> Path:
    sessions_dir = settings.UPLOAD_DIR / "pdf_sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    return sessions_dir


def _cleanup_expired_pdf_sessions(max_age_seconds: int = 86400) -> None:
    """Deletes staged PDF session directories older than 24 hours."""
    sessions_dir = _get_pdf_sessions_dir()
    cutoff = time.time() - max_age_seconds
    for child in sessions_dir.iterdir():
        if child.is_dir():
            try:
                if child.stat().st_mtime < cutoff:
                    shutil.rmtree(child, ignore_errors=True)
            except Exception:
                pass


def _resolve_staged_pdf_file(session_id: str, filename: str) -> Path:
    if not _PDF_SESSION_RE.match(session_id or "") or not _PDF_FILENAME_RE.match(filename or ""):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid PDF session or filename.",
        )
    target = (_get_pdf_sessions_dir() / session_id / filename).resolve()
    sessions_root = _get_pdf_sessions_dir().resolve()
    if sessions_root not in target.parents or not target.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Staged PDF page not found.",
        )
    return target


def _render_pdf_on_disk(
    temp_pdf_path: Path,
    original_filename: str,
    scale: float,
    output_dir: Optional[str],
    mode: str,
) -> Dict[str, Any]:
    import io
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(str(temp_pdf_path))
    except Exception as exc:
        logger.error(f"Failed to open PDF document: {exc}")
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Could not parse PDF document: {exc}",
        )

    try:
        total_pages = len(pdf)
        if total_pages == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="PDF document contains 0 pages.",
            )
        if total_pages > settings.MAX_PDF_PAGES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"PDF contains {total_pages} pages; maximum supported per upload is {settings.MAX_PDF_PAGES} pages.",
            )

        is_staged = (mode == "staged")
        session_id = f"sess-{int(time.time()*1000)}-{os.urandom(4).hex()}"
        staged_dir = None
        if is_staged:
            _cleanup_expired_pdf_sessions()
            staged_dir = _get_pdf_sessions_dir() / session_id
            staged_dir.mkdir(parents=True, exist_ok=True)

        target_dir = None
        if not is_staged and output_dir and os.path.isdir(output_dir):
            target_dir = Path(output_dir)

        base_stem = Path(original_filename or "sheet").stem
        unique_prefix = f"pdf-{int(time.time()*1000)}-{os.urandom(4).hex()}"
        pages_data = []

        for idx in range(total_pages):
            page_num = idx + 1
            page = pdf[idx]
            try:
                pil_img = page.render(scale=scale).to_pil()
            finally:
                try:
                    page.close()
                except Exception:
                    pass
            if pil_img.mode != "RGB":
                pil_img = pil_img.convert("RGB")

            if is_staged and staged_dir is not None:
                page_filename = f"page_{page_num:03d}.jpg"
                dest_path = staged_dir / page_filename
                pil_img.save(dest_path, "JPEG", quality=88)
                pages_data.append({
                    "page_number": page_num,
                    "filename": page_filename,
                    "original_name": f"{base_stem} (Page {page_num})",
                    "width": pil_img.width,
                    "height": pil_img.height,
                    "size_bytes": os.path.getsize(dest_path),
                    "image_url": f"/v2/pdf-sessions/{session_id}/{page_filename}",
                })
                continue

            page_filename = f"{unique_prefix}-p{page_num:03d}.jpg"
            page_info = {
                "page_number": page_num,
                "filename": page_filename,
                "original_name": f"{base_stem} (Page {page_num})",
                "width": pil_img.width,
                "height": pil_img.height,
            }

            if target_dir:
                dest_path = target_dir / page_filename
                pil_img.save(dest_path, "JPEG", quality=92)
                page_info["file_path"] = str(dest_path.resolve())
                page_info["size_bytes"] = os.path.getsize(dest_path)
            else:
                buf = io.BytesIO()
                pil_img.save(buf, "JPEG", quality=92)
                raw_bytes = buf.getvalue()
                page_info["base64_data"] = base64.b64encode(raw_bytes).decode("utf-8")
                page_info["size_bytes"] = len(raw_bytes)

            pages_data.append(page_info)

        logger.info(f"Successfully converted PDF ({total_pages} pages, mode={mode}) to images.")
        resp: Dict[str, Any] = {
            "success": True,
            "filename": original_filename,
            "total_pages": total_pages,
            "mode": "staged" if is_staged else "base64",
            "pages": pages_data,
        }
        if is_staged:
            resp["session_id"] = session_id
        return resp
    finally:
        pdf.close()


@router.post("/convert-pdf")
async def convert_pdf_endpoint(
    request: Request,
    file: UploadFile = File(..., description="PDF file containing exam sheets"),
    scale: float = Form(2.0),
    output_dir: Optional[str] = Form(None),
    mode: str = Form("base64"),
    current_key: KeyInfo = Depends(get_current_key),
):
    """
    Streams an uploaded PDF document to temp disk (up to MAX_PDF_UPLOAD_MB / MAX_PDF_PAGES)
    and renders each page as JPEG images (base64 inline, local dir, or disk-staged session mode).
    """
    rate_limiter.check_rate_limit(current_key.key_id, current_key.rate_limit_rpm)
    ext = Path(file.filename or "").suffix.lower()
    if ext != ".pdf":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file format '{ext}'. Expected a .pdf document.",
        )

    mode_norm = (mode or "base64").strip().lower()
    if mode_norm not in ("base64", "staged"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid mode '{mode}'. Expected 'base64' or 'staged'.",
        )

    settings.TEMP_DIR.mkdir(parents=True, exist_ok=True)
    max_pdf_bytes = settings.MAX_PDF_UPLOAD_MB * 1024 * 1024
    temp_pdf_path: Optional[Path] = None

    try:
        with tempfile.NamedTemporaryFile(
            dir=str(settings.TEMP_DIR),
            prefix="upload_pdf_",
            suffix=".pdf",
            delete=False,
        ) as tmp_fp:
            temp_pdf_path = Path(tmp_fp.name)
            total_bytes = 0
            checked_magic = False
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_pdf_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Uploaded file exceeds {settings.MAX_PDF_UPLOAD_MB}MB PDF limit.",
                    )
                if not checked_magic:
                    stripped = chunk.lstrip()
                    if stripped:
                        if not stripped.startswith(b"%PDF-"):
                            raise HTTPException(
                                status_code=status.HTTP_400_BAD_REQUEST,
                                detail="Uploaded file is empty or is not a valid PDF.",
                            )
                        checked_magic = True
                tmp_fp.write(chunk)

        if total_bytes < 10 or not checked_magic:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded file is empty, exceeds limit, or is not a valid PDF.",
            )

        return await run_in_threadpool(
            _render_pdf_on_disk,
            temp_pdf_path,
            file.filename or "sheet.pdf",
            scale,
            output_dir,
            mode_norm,
        )
    finally:
        if temp_pdf_path is not None:
            try:
                temp_pdf_path.unlink(missing_ok=True)
            except Exception:
                pass


@router.get("/pdf-sessions/{session_id}/{filename}")
async def get_staged_pdf_page(
    session_id: str,
    filename: str,
    current_key: KeyInfo = Depends(get_current_key),
):
    """Serves a disk-staged PDF page JPEG preview for authenticated UI clients."""
    target = _resolve_staged_pdf_file(session_id, filename)
    return FileResponse(str(target), media_type="image/jpeg")


@router.post("/predict-staged")
async def predict_staged_v2(
    request: Request,
    session_id: str = Form(...),
    filename: str = Form(...),
    subject_code_declared: Optional[str] = Form(None),
    extract_total_marks: bool = Form(True),
    extract_question_marks: bool = Form(False),
    phase: Optional[str] = Form("full"),
    enable_m7_rules: Optional[bool] = Form(None),
    enable_page_localiser: Optional[bool] = Form(None),
    current_key: KeyInfo = Depends(get_current_key),
):
    """Zero-copy OCR v2 prediction endpoint reading directly from disk-staged PDF session JPEG."""
    if not extract_question_marks and request.query_params.get("extract_question_marks", "").lower() in ("true", "1"):
        extract_question_marks = True
    rate_limiter.check_rate_limit(current_key.key_id, current_key.rate_limit_rpm)
    target = _resolve_staged_pdf_file(session_id, filename)
    content = await run_in_threadpool(target.read_bytes)
    pipeline = get_pipeline()
    return await _run_predict_bytes_async(
        content=content,
        filename=filename,
        pipeline=pipeline,
        content_type="image/jpeg",
        current_key=current_key,
        extract_total_marks=extract_total_marks,
        extract_question_marks=extract_question_marks,
        phase=phase,
        enable_m7_rules=enable_m7_rules,
        enable_page_localiser=enable_page_localiser,
        subject_code_declared=subject_code_declared,
    )


# ==============================================================================
# DESKTOP UPDATE STATUS & LOCAL ACTION COORDINATION (ZERO OUTBOUND NETWORK)
# ==============================================================================

_UPDATE_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+.*)?$")


def _get_update_state_dir(
    platform_name: Optional[str] = None,
    os_name: Optional[str] = None,
) -> Path:
    override = os.environ.get("EXAMSCAN_STATE_DIR", "").strip()
    if override:
        p = Path(override)
    elif (os.name if os_name is None else os_name) == "nt":
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        p = Path(local_app) / "ExamScan"
    elif (sys.platform if platform_name is None else platform_name) == "darwin":
        p = Path.home() / "Library" / "Application Support" / "ExamScan"
    else:
        xdg_data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        p = Path(xdg_data) / "ExamScan"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _parse_semver_tuple(v: str):
    m = _UPDATE_SEMVER_RE.match((v or "").strip())
    if not m:
        return None
    pre = tuple(int(t) if t.isdigit() else t for t in m.group(4).split(".")) if m.group(4) else ()
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 0 if m.group(4) else 1, pre)


def _is_newer_semver(candidate: Optional[str], current: Optional[str]) -> bool:
    if not candidate or not current:
        return False
    ct = _parse_semver_tuple(candidate)
    cu = _parse_semver_tuple(current)
    if not ct or not cu:
        return False
    if ct[:4] != cu[:4]:
        return ct[:4] > cu[:4]
    if ct[4] == cu[4]:
        return False
    for a, b in zip(ct[4], cu[4]):
        if type(a) is type(b):
            if a != b:
                return a > b
        else:
            return isinstance(b, int)
    return len(ct[4]) > len(cu[4])


def _read_local_json(path: Path, default: Dict[str, Any]) -> Dict[str, Any]:
    if not path.exists():
        return dict(default)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else dict(default)
    except Exception:
        return dict(default)


def _write_local_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _build_update_status_payload() -> Dict[str, Any]:
    from app.jobs import job_store

    state_dir = _get_update_state_dir()
    ver_file = Path(__file__).resolve().parent.parent / "VERSION"
    current_version = ver_file.read_text(encoding="utf-8").strip() if ver_file.exists() else settings.APP_VERSION

    status_data = _read_local_json(state_dir / "update_status.json", {})
    prefs_data = _read_local_json(
        state_dir / "update_prefs.json",
        {"skipped_version": None, "dismissed_version": None, "auto_check": True},
    )

    latest_version = status_data.get("latest_version")
    newer = _is_newer_semver(latest_version, current_version)
    skipped_ver = prefs_data.get("skipped_version")
    dismissed_ver = prefs_data.get("dismissed_version")
    active_jobs = job_store.list_active_count()
    env_disabled = os.getenv("EXAMSCAN_DISABLE_UPDATE_CHECK", "").lower() in {"1", "true", "yes"}
    auto_disabled = env_disabled or (prefs_data.get("auto_check") is False)

    return {
        "current_version": current_version,
        "latest_version": latest_version,
        "tag": status_data.get("tag"),
        "update_available": bool(newer and skipped_ver != latest_version),
        "banner_dismissed": bool(latest_version and dismissed_ver == latest_version),
        "skipped_version": skipped_ver,
        "dismissed_version": dismissed_ver,
        "release_notes": status_data.get("release_notes") or [],
        "installer_filename": status_data.get("installer_filename"),
        "installer_url": status_data.get("installer_url"),
        "size_bytes": status_data.get("size_bytes"),
        "sha256": status_data.get("sha256"),
        "download_state": status_data.get("download_state") or ("disabled" if auto_disabled else "idle"),
        "downloaded_installer": status_data.get("downloaded_installer"),
        "error": status_data.get("error"),
        "checked_at": status_data.get("checked_at"),
        "active_jobs": active_jobs,
        "can_install_now": active_jobs == 0,
        "auto_check_disabled": auto_disabled,
    }


class UpdateActionRequest(BaseModel):
    action: str
    version: Optional[str] = None


@router.get("/system/update-status", summary="Read cached local desktop update status")
async def get_system_update_status():
    """
    Returns cached update availability, release notes, and active job guard
    purely from local disk (%LOCALAPPDATA%/ExamScan). Makes zero outbound calls.
    """
    return _build_update_status_payload()


@router.post("/system/update-action", summary="Record local update preference or queue desktop updater action")
async def post_system_update_action(
    request: Request,
    req: UpdateActionRequest,
    current_key: KeyInfo = Depends(get_current_key),
):
    """
    Updates local user preferences ('skip', 'dismiss', 'clear_skip') or writes
    a local desktop trigger ('check', 'install') handled by packaging/updater.py.
    """
    action = (req.action or "").strip().lower()
    if action not in {"check", "install", "skip", "dismiss", "clear_skip"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported update action '{req.action}'.",
        )

    state_dir = _get_update_state_dir()
    prefs_path = state_dir / "update_prefs.json"
    status_path = state_dir / "update_status.json"
    cmd_path = state_dir / "update_command.json"

    prefs = _read_local_json(prefs_path, {"skipped_version": None, "dismissed_version": None, "auto_check": True})
    st = _read_local_json(status_path, {})
    target_ver = (req.version or st.get("latest_version") or "").strip() or None

    if action == "skip":
        prefs["skipped_version"] = target_ver
        _write_local_json(prefs_path, prefs)
    elif action == "dismiss":
        prefs["dismissed_version"] = target_ver
        _write_local_json(prefs_path, prefs)
    elif action == "clear_skip":
        prefs["skipped_version"] = None
        prefs["dismissed_version"] = None
        _write_local_json(prefs_path, prefs)
    elif action == "check":
        st["download_state"] = "checking"
        st["error"] = None
        _write_local_json(status_path, st)
        _write_local_json(
            cmd_path,
            {
                "action": "check",
                "requested_at": datetime.now(timezone.utc).isoformat(),
                "api_base_url": str(request.base_url).rstrip("/"),
            },
        )
    elif action == "install":
        from app.jobs import job_store

        active_jobs = job_store.list_active_count()
        if active_jobs > 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot start update while {active_jobs} OCR job(s) are still processing.",
            )
        st["download_state"] = "downloading"
        st["error"] = None
        _write_local_json(status_path, st)
        _write_local_json(
            cmd_path,
            {
                "action": "install",
                "requested_at": datetime.now(timezone.utc).isoformat(),
                "requested_version": target_ver,
                "api_base_url": str(request.base_url).rstrip("/"),
            },
        )

    return {"accepted": True, "action": action, "status": _build_update_status_payload()}


class SystemExitRequest(BaseModel):
    force: bool = False


@router.post("/system/exit", summary="Gracefully drain and shut down ExamScan Desktop")
async def post_system_exit(
    request: Request,
    req: Optional[SystemExitRequest] = None,
    admin: KeyInfo = Depends(require_admin),
):
    """
    Drains jobs and initiates full ExamScan Desktop process shutdown.
    Refuses with 409 Conflict while active OCR jobs are running unless force=true.
    """
    from app.jobs import job_store

    force = bool(req.force) if req is not None else False
    active_jobs = job_store.list_active_count()
    if active_jobs > 0 and not force:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot exit while {active_jobs} OCR job(s) are still processing. Confirm force exit to abort.",
        )

    job_store.initiate_shutdown()

    state_dir = _get_update_state_dir()
    _write_local_json(
        state_dir / "update_command.json",
        {
            "action": "exit",
            "force": force,
            "requested_at": datetime.now(timezone.utc).isoformat(),
        },
    )

    shutdown_fn = getattr(request.app.state, "request_shutdown_fn", None)
    if callable(shutdown_fn):
        shutdown_fn()

    return {"exiting": True, "active_jobs": active_jobs, "forced": force}



"""
Unit tests for ocr_v2.formats (Format 1 color-agnostic detection).
"""

import cv2
import numpy as np
from pathlib import Path
import pytest
from ocr_v2.formats import FormatDetector, FormatIdentificationResult

ROOT = Path(__file__).resolve().parents[1]


def test_format_detector_rejects_blank():
    detector = FormatDetector()
    blank = np.full((1414, 1000, 3), 255, dtype=np.uint8)
    res = detector.identify(blank)
    assert res.format_id == "UNKNOWN"
    assert res.needs_review
    assert "BLANK_OR_UNIFORM_IMAGE" in res.reasons


def test_format_detector_rejects_invalid_aspect():
    detector = FormatDetector()
    # Aspect ratio = 1400 / 900 = 1.55 (landscape)
    landscape = np.full((900, 1400, 3), 200, dtype=np.uint8)
    landscape[100:200, 100:500] = 50
    res = detector.identify(landscape)
    assert res.format_id == "UNKNOWN"
    assert res.needs_review
    assert any("INVALID_ASPECT_RATIO" in r for r in res.reasons)


@pytest.mark.parametrize(
    "line_bgr",
    [
        (20, 20, 220),   # Red ink
        (30, 30, 30),    # Black ink
        (200, 60, 20),   # Blue ink
        (110, 110, 110), # Grayscale
    ],
)
def test_format_detector_format_original_synthetic_color_agnostic(line_bgr):
    detector = FormatDetector()
    img = np.full((1414, 1000, 3), 235, dtype=np.uint8)

    cx, cy, bw, bh = 750, 440, 420, 50
    x1, y1 = int(cx - bw / 2), int(cy - bh / 2)
    x2, y2 = int(cx + bw / 2), int(cy + bh / 2)
    cv2.rectangle(img, (x1, y1), (x2, y2), line_bgr, 3)
    cell_w = bw / 12.0
    for i in range(1, 12):
        cv2.line(img, (int(x1 + i * cell_w), y1), (int(x1 + i * cell_w), y2), line_bgr, 2)

    res = detector.identify(img)
    assert res.format_id == "format_original"
    assert not res.needs_review
    assert res.confidence >= 0.65


def test_format_detector_rejects_non_cover_dense_document():
    detector = FormatDetector()
    fake = np.full((2200, 1600, 3), 245, dtype=np.uint8)
    for y in range(150, 2000, 70):
        cv2.putText(fake, "ANNUAL REPORT SECTION 2026 DOCUMENT", (120, y), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (20, 20, 20), 2)
    cv2.rectangle(fake, (100, 1100), (1500, 1750), (30, 30, 30), 3)
    res = detector.identify(fake)
    assert res.format_id == "UNKNOWN"

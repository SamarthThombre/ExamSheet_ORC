"""
tests_v2/test_cross_platform_parity.py:
Layer 1 deterministic cross-OS parity suite (runs identically on Linux, Windows, macOS):
- Enforces ONNX Runtime CPUExecutionProvider determinism (no CoreML/GPU drift).
- Validates end-to-end /v2/predict pipeline schema using a committed CI-safe synthetic cover sheet (no data/ dependency).
- Validates CO/PO OOXML workbook structure & layout parity across OSes.
"""

from __future__ import annotations

import base64
import io
import json
import os
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from starlette.testclient import TestClient

os.environ["USE_OCR_V2"] = "1"

from app.main import app
from app.routers_v2 import router as router_v2
from ocr_v2.cell_reader import get_ort_session

if not any(getattr(route, "path", "").startswith("/v2") for route in app.routes):
    app.include_router(router_v2)

ROOT = Path(__file__).resolve().parents[1]


def _make_synthetic_sheet_png() -> bytes:
    img = Image.new("RGB", (850, 1100), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, 810, 140], outline=(160, 40, 40), width=4)
    draw.rectangle([500, 190, 790, 260], outline=(180, 40, 40), width=3)
    draw.rectangle([60, 520, 790, 860], outline=(180, 40, 40), width=3)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_onnx_runtime_pinned_to_cpu_execution_provider():
    sess = get_ort_session()
    providers = sess.get_providers()
    assert providers == ["CPUExecutionProvider"], (
        f"ONNX providers drifted to {providers}; must stay CPUExecutionProvider for deterministic results"
    )


def test_synthetic_predict_schema_without_local_data_dir():
    png_bytes = _make_synthetic_sheet_png()
    with TestClient(app) as client:
        resp = client.post(
            "/v2/predict",
            files={"file": ("ci_synthetic_sheet.png", png_bytes, "image/png")},
            data={"extract_total_marks": "true", "extract_question_marks": "true"},
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    for required_key in (
        "format_id",
        "enrolment",
        "subject_code",
        "total_marks",
        "alignment",
        "needs_review",
        "rescan_recommended",
        "review_reasons",
        "latency_ms",
    ):
        assert required_key in data, f"Missing key {required_key} in /v2/predict output"


def test_frontend_co_po_xlsx_and_pdf_cross_os_parity():
    node_exe = shutil.which("node")
    if not node_exe:
        pytest.skip("Node.js unavailable in environment")

    app_js = (ROOT / "frontend" / "app.js").as_posix()
    script = f"""
const app = require({json.dumps(app_js)});
const sheets = [
  {{ id: 2, final_enrolment: '0801CA251002', final_total_marks: 50, q1: 10, q2: 10, q3: 10, q4: 10, q5: 10, is_confirmed: false, verified_by_user: false }},
  {{ id: 1, final_enrolment: '0801CA251001', final_total_marks: 60, q1: 12, q2: 12, q3: 12, q4: 12, q5: 12, is_confirmed: true, verified_by_user: true }},
];
const roster = {{
  '0801CA251001': {{ roll: '0801CA251001', name: 'Alice', email: 'a@example.edu' }},
  '0801CA251002': {{ roll: '0801CA251002', name: 'Bob', email: 'b@example.edu' }},
}};
const cfg = app.normalizeCoConfig({{
  directWeightPct: 80,
  indirect: {{
    enabled: true,
    coLevels: [2, 2, 2, 2, 2],
    surveyRows: [{{ roll: '0801CA251001', name: 'Alice', email: 'a@example.edu', q: [2, 2, 2, 2, 2] }}],
  }},
  poMatrix: {{ CO1: {{ PO1: 3 }}, CO2: {{ PO1: 3 }} }},
}});
const wb = app.buildCOWorkbookXlsx(sheets, 'CT10718', roster, cfg, 'Parity Exam');
const pdf = app.buildCoReportPdf(sheets, 'CT10718', roster, cfg, 'Parity Exam');
process.stdout.write(JSON.stringify({{
  wbB64: Buffer.from(wb).toString('base64'),
  pdfB64: Buffer.from(pdf).toString('base64')
}}));
"""
    res = subprocess.run([node_exe, "-e", script], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout)

    wb_bytes = base64.b64decode(out["wbB64"])
    with zipfile.ZipFile(io.BytesIO(wb_bytes), "r") as zf:
        assert zf.testzip() is None
        for idx in range(1, 5):
            ET.fromstring(zf.read(f"xl/worksheets/sheet{idx}.xml"))

    import pypdfium2 as pdfium

    pdf_bytes = base64.b64decode(out["pdfB64"])
    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        assert len(doc) == 1
        txt = doc[0].get_textpage().get_text_range()
        assert "0801CA251001" in txt and "0801CA251002" in txt and "PO1" in txt
        # Ascending enrolment sort parity check
        assert txt.index("0801CA251001") < txt.index("0801CA251002")
    finally:
        doc.close()
